"""Load the settings once at start-up, and read the Home Assistant credential.

No message here ever repeats a configured value: a settings file is where a token gets pasted
under the wrong key.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import yaml
from pydantic import ValidationError

from haso_house.domain import HasoError
from haso_house.ports import ConfigSource, LogEvent, Telemetry
from haso_mcp.config.models import ENV_PREFIX, Settings

SUPERVISOR_CREDENTIAL_VARIABLE = "SUPERVISOR_TOKEN"
"""Where the Supervisor puts an add-on's credential. Not configurable."""

MAX_CREDENTIAL_BYTES = 4096
"""A credential file holds one token. Anything larger is some other file."""

_VALUE_ERROR_PREFIX = "Value error, "
_UNDECODABLE = "\N{REPLACEMENT CHARACTER}"
_CREDENTIAL_RULE = "must hold exactly one token, and nothing else"
_MODE_KEY = "mode"


class ConfigError(HasoError):
    """A configuration source failed validation.

    `source` is the one at fault; `error_type` is a class name, never a message.
    """

    def __init__(
        self, source: ConfigSource, message: str, *, error_type: str = "ConfigError"
    ) -> None:
        super().__init__(message)
        self.source = source
        self.error_type = error_type


@dataclass(frozen=True, slots=True)
class _Problem:
    """One validation finding, already attributed to the source that supplied the key."""

    source: ConfigSource
    text: str


def load_settings(
    path: Path | None,
    environ: Mapping[str, str],
    defaults: Mapping[str, Path] = MappingProxyType({}),
) -> Settings:
    """Return the validated settings: the file at `path`, overridden by `HASO_MCP_*` variables.

    `path` None configures from `environ` alone; an empty variable counts as unset. `defaults`
    stand in for keys that neither gives, for a command that needs no value there. Raises
    `ConfigError`, which names the source that supplied the refused key and never a value.
    """
    from_file = _read_settings_file(path)
    from_environment = _environment_overrides(environ)
    try:
        return Settings.model_validate({**defaults, **from_file, **from_environment})
    except ValidationError as error:
        findings = error.errors(include_url=False, include_context=False, include_input=False)
        problems = [
            _attribute(finding["loc"], finding["msg"], path, from_environment)
            for finding in findings
        ]
    # Raised out here, not inside `except`: the ValidationError holds the refused VALUES, and a
    # chained exception would carry them into whatever prints this one.
    raise ConfigError(
        problems[0].source,
        "; ".join(problem.text for problem in problems),
        error_type=ValidationError.__name__,
    )


def read_ha_token(settings: Settings, environ: Mapping[str, str]) -> str:
    """Return the Home Assistant credential for the configured mode. It is kept nowhere else.

    Raises `ConfigError`, quoting no part of a credential, unless it finds exactly one token.
    """
    if settings.mode == "supervisor":
        return _supervisor_credential(environ)
    return _read_credential_file(settings.ha_token_file)


def report_config_error(error: ConfigError, telemetry: Telemetry) -> None:
    """Write the `config.invalid` log event for `error`, for whoever caught it at start-up."""
    telemetry.event(LogEvent.CONFIG_INVALID, source=error.source, error_type=error.error_type)


def _read_settings_file(path: Path | None) -> dict[str, object]:
    if path is None:
        return {}
    label = f"settings file {path}"
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise _file_error(label, "cannot be read", error) from error
    document = _parse_yaml(label, raw)
    if document is None:  # an empty file configures nothing; the environment may make up for it
        return {}
    if not isinstance(document, dict) or not all(
        isinstance(key, str) for key in cast("dict[object, object]", document)
    ):
        raise ConfigError(
            ConfigSource.SETTINGS_FILE, f"{label}: must hold a mapping of setting names"
        )
    return cast("dict[str, object]", document)


class _NoRepeatsLoader(yaml.SafeLoader):
    """The safe YAML loader, but a key written twice is an error: PyYAML lets the last one win."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise yaml.MarkedYAMLError(problem="a repeated key", problem_mark=node.start_mark)
        return mapping


def load_yaml(raw: bytes) -> Any:
    """Parse one owner-written YAML document safely; a mapping key written twice is an error.

    For the settings file, policy.yaml and household.yaml. `haso_house.keys` keeps a loader of
    its own for clients.yaml, because the core may not import the adapter.
    """
    return yaml.load(raw, Loader=_NoRepeatsLoader)  # noqa: S506  a SafeLoader


def _parse_yaml(label: str, raw: bytes) -> object:
    try:
        return load_yaml(raw)
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        # Not only syntax: PyYAML builds dates and integers while it loads, so a malformed date,
        # a number of thousands of digits or very deep nesting end here as well.
        what = f"is not valid YAML, or a key is written twice{_line_of(error)}"
        failure = _file_error(label, what, error)
    # Raised out here for the same reason as above: a YAML error quotes the text it stumbled over.
    raise failure


def read_owner_text(key: str, path: Path | None) -> str:
    """The text of an owner-written resource (`persona_file`, `quirks_file`); empty when unset.

    Raises:
        ConfigError: The file is missing, another user's, or not UTF-8. Never quoting it.
    """
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:  # missing, another user's, or not UTF-8
        told, kind = f"{key} {path} cannot be read", type(error).__name__
    raise ConfigError(ConfigSource.SETTINGS_FILE, told, error_type=kind)  # out here: unchained


def unreadable(error: OSError) -> str:
    """Why a configured file could not be opened: a typo in a path is said as what it is."""
    if isinstance(error, FileNotFoundError):
        return "does not exist"
    return f"cannot be read ({type(error).__name__})"


def _file_error(label: str, what: str, error: Exception) -> ConfigError:
    return ConfigError(
        ConfigSource.SETTINGS_FILE,
        f"{label}: {what} ({type(error).__name__})",
        error_type=type(error).__name__,
    )


def _line_of(error: Exception) -> str:
    mark = getattr(error, "problem_mark", None)
    line = getattr(mark, "line", None)
    return f" at line {line + 1}" if isinstance(line, int) else ""


def _environment_overrides(environ: Mapping[str, str]) -> dict[str, object]:
    found = {name: environ.get(ENV_PREFIX + name.upper(), "") for name in Settings.model_fields}
    return {name: value for name, value in found.items() if value.strip()}


def _attribute(
    location: Sequence[int | str], message: str, path: Path | None, overrides: Mapping[str, object]
) -> _Problem:
    what = message.removeprefix(_VALUE_ERROR_PREFIX)
    key = str(location[0]) if location else None
    # A finding that names no key is about the settings as a whole, and the one such rule says
    # what a mode needs. The source that CHOSE the mode is at fault, not the one it left valid.
    blamed = key if key is not None else _MODE_KEY
    if blamed in overrides or path is None:
        variable = f"{ENV_PREFIX}{blamed.upper()}"
        return _Problem(ConfigSource.ENVIRONMENT, f"environment {variable}: {what}")
    named = what if key is None else f"{key}: {what}"
    return _Problem(ConfigSource.SETTINGS_FILE, f"settings file {path}: {named}")


def _read_credential_file(path: Path | None) -> str:
    label = f"credential file {path}"
    if path is None:
        raise _credential_error("credential file: ha_token_file is not set")
    try:
        with path.open("rb") as stream:
            mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
            raw = stream.read(MAX_CREDENTIAL_BYTES + 1)
    except OSError as error:
        raise _credential_error(
            f"{label}: cannot be read ({type(error).__name__})", type(error).__name__
        ) from error
    # Others only, not group: systemd grants a credential through an ACL, whose mask shows up as
    # the group bits (0440, root-owned), and 0640 root:haso-mcp is this project's own convention.
    if mode & 0o007:
        raise _credential_error(f"{label}: open to every user of this machine: chmod 600 it")
    if len(raw) > MAX_CREDENTIAL_BYTES:
        raise _credential_error(f"{label}: larger than {MAX_CREDENTIAL_BYTES} bytes, not a token")
    # Decoded leniently and judged afterwards, so that no decoding error quotes a byte of it.
    token = _one_token(raw.decode("utf-8", errors="replace"))
    if token is None:
        raise _credential_error(f"{label}: {_CREDENTIAL_RULE}")
    return token


def _supervisor_credential(environ: Mapping[str, str]) -> str:
    label = f"environment {SUPERVISOR_CREDENTIAL_VARIABLE}"
    value = environ.get(SUPERVISOR_CREDENTIAL_VARIABLE, "")
    if not value.strip():
        raise ConfigError(
            ConfigSource.ENVIRONMENT,
            f"{label}: not set, and supervisor mode takes its credential from there",
        )
    token = _one_token(value)
    if token is None:
        raise ConfigError(ConfigSource.ENVIRONMENT, f"{label}: {_CREDENTIAL_RULE}")
    return token


def _one_token(text: str) -> str | None:
    """Return the one token `text` holds, trimmed, or None.

    A token is printable, has no inner white space and fits `MAX_CREDENTIAL_BYTES`: a line break
    must never reach a frame or a header.
    """
    token = text.strip()
    if not token or " " in token or _UNDECODABLE in token or not token.isprintable():
        return None
    return token if len(token.encode()) <= MAX_CREDENTIAL_BYTES else None


def _credential_error(message: str, error_type: str = "ConfigError") -> ConfigError:
    return ConfigError(ConfigSource.CREDENTIAL_FILE, message, error_type=error_type)

"""Load the settings once at start-up, and read the Home Assistant credential.

`load_settings` layers the environment over the settings file and validates the result; every
failure is a `ConfigError` that names the source at fault. `read_ha_token` fetches the credential
the way the deployment mode says: from the credential FILE in `standalone`, from the Supervisor's
environment variable in `supervisor`. The environment always arrives as an argument, so nothing
here reads the process environment behind a caller's back, and no message ever repeats a
configured VALUE: a settings file is where a token gets pasted under the wrong key.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml
from pydantic import ValidationError

from haso_house.domain.errors import HasoError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import ConfigSource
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
    """A configuration source failed validation; the process reports it in one line and exits.

    Attributes:
        source: The source at fault, as the `config.invalid` log event names it.
        error_type: The class name of the underlying failure. Never a message.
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


def load_settings(path: Path | None, environ: Mapping[str, str]) -> Settings:
    """Return the validated settings: the file at `path`, overridden by `HASO_MCP_*` variables.

    Args:
        path: The YAML settings file, or None to configure from the environment alone.
        environ: The environment to read; the caller passes `os.environ`. An empty variable
            counts as unset.

    Raises:
        ConfigError: The file cannot be read or is not a YAML mapping, or a value is refused. A
            refused value is blamed on the environment when a variable supplied it (or when there
            is no file), otherwise on the settings file; what a MODE lacks is blamed on whichever
            of the two chose the mode. The message names the key, never a value.
    """
    from_file = _read_settings_file(path)
    from_environment = _environment_overrides(environ)
    try:
        return Settings.model_validate({**from_file, **from_environment})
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

    Raises:
        ConfigError: `standalone`: the credential file is missing, unreadable, too large or does
            not hold exactly one token (`credential_file`). `supervisor`: the Supervisor's
            variable is unset or does not hold exactly one token (`environment`). No message
            contains any part of a credential.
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


def _parse_yaml(label: str, raw: bytes) -> object:
    try:
        return yaml.safe_load(raw)
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        # Not only syntax: PyYAML builds dates and integers while it loads, so a scalar that
        # merely LOOKS like a date, a number of thousands of digits, or nesting deep enough to
        # exhaust the stack end here as well.
        failure = _file_error(label, f"is not valid YAML{_line_of(error)}", error)
    # Raised out here for the same reason as above: a YAML error quotes the text it stumbled over.
    raise failure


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
            raw = stream.read(MAX_CREDENTIAL_BYTES + 1)
    except OSError as error:
        raise _credential_error(
            f"{label}: cannot be read ({type(error).__name__})", type(error).__name__
        ) from error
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
    """Return the one token `text` holds, its surrounding white space trimmed, or None.

    One token is printable characters with no white space between them, in at most
    `MAX_CREDENTIAL_BYTES`. Anything else is some other content (two lines, a pasted header, a
    binary file), and a credential with a line break in it must never reach a frame or a header.
    The same rule holds wherever the credential comes from.
    """
    token = text.strip()
    if not token or " " in token or _UNDECODABLE in token or not token.isprintable():
        return None
    return token if len(token.encode()) <= MAX_CREDENTIAL_BYTES else None


def _credential_error(message: str, error_type: str = "ConfigError") -> ConfigError:
    return ConfigError(ConfigSource.CREDENTIAL_FILE, message, error_type=error_type)

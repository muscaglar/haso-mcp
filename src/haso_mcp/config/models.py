"""The server's settings: every key of docs/CONTRACTS.md section 10, validated once at start-up.

One model serves both deployment modes. `standalone` needs the Home Assistant URL and the FILE
that holds its long-lived token; `supervisor` ignores both, because the address and the credential
come from the Supervisor. The token itself is never a setting, so it cannot turn up in a `repr`,
a dump or a validation message. There is deliberately NO `workers` setting: challenges, session
taint and rate limits are in-process state, so the server always runs as one worker.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal, Self, cast
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from haso_house.ports import LogLevel

ENV_PREFIX = "HASO_MCP_"
"""An environment variable `HASO_MCP_<KEY>` overrides the key of the settings file."""

MAX_BODY_BYTES_LIMIT = 1_048_576
"""The largest body cap that can be configured: a cap nobody can reach is not a cap."""

MAX_CLIENTS_RELOAD_S = 300.0
"""The slowest poll of clients.yaml. Revoking a key must take effect in minutes, never "never"."""

MAX_AUDIT_MB = 1024
"""The largest audit file. Actuation fails closed when the log cannot be written, so the log must
never be allowed to fill the disk it lives on."""

MAX_AUDIT_KEEP_FILES = 100
"""The most rotated audit files that are kept, for the same reason."""

_SUPERVISOR_IGNORES = frozenset({"ha_url", "ha_token_file"})
_WEBSOCKET_SCHEMES = frozenset({"ws", "wss"})
_HTTP_SCHEMES = frozenset({"http", "https"})
_NOTHING_BUT_AN_ADDRESS = "with a host and no user, password, query or fragment"


class Settings(BaseSettings):
    """Everything an operator configures. Frozen, and unknown keys are refused.

    Build it with `haso_mcp.config.load_settings`, which layers the environment over the
    settings file. Constructed directly, it reads NOTHING but its arguments: the loader is the one
    reader of the environment, so that a test or a second call cannot pick up stray variables.

    Attributes:
        mode: `standalone` (a systemd service with its own token) or `supervisor` (an add-on).
        ha_url: The Home Assistant WebSocket URL, an address and nothing else (see
            `_is_plain_url`). Required in `standalone`, ignored otherwise.
        ha_token_file: A FILE holding the long-lived token (a systemd credential). Required in
            `standalone`, ignored otherwise.
        bind_host: Where the server listens. v0.1 accepts a literal loopback address only.
        bind_port: The TCP port.
        allowed_hosts: `Host` values the gate accepts. In the environment, separate with commas.
        max_body_bytes: The gate's body cap.
        policy_file: The path of policy.yaml.
        clients_file: The path of clients.yaml.
        data_dir: Where `audit.jsonl` and `outbox.jsonl` live.
        audit_max_mb: The audit log rotates at this size (at most `MAX_AUDIT_MB`).
        audit_keep_files: How many rotated audit files are kept (at most `MAX_AUDIT_KEEP_FILES`).
        clients_reload_s: How often clients.yaml is checked for changes: a finite number of
            seconds, at most `MAX_CLIENTS_RELOAD_S`, because this is how fast a key is revoked.
        persona_file: The text of `house://persona`, if any.
        quirks_file: The text of `house://quirks`, if any.
        log_format: `json` lines for production, `console` key-values for development.
        log_level: The lowest level that is written.
        log_content: Allow personal content at `debug`. v0.1 declares no event that carries any.
        otlp_endpoint: Export traces to this http(s) address when set (needs the `otlp` extra).
    """

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="forbid", frozen=True)

    mode: Literal["standalone", "supervisor"]
    ha_url: str | None = None
    ha_token_file: Path | None = None
    bind_host: str = "127.0.0.1"
    bind_port: int = Field(default=8765, ge=1, le=65535)
    allowed_hosts: tuple[str, ...] = ("127.0.0.1:*", "localhost:*")
    max_body_bytes: int = Field(default=65536, ge=1, le=MAX_BODY_BYTES_LIMIT)
    policy_file: Path
    clients_file: Path
    data_dir: Path
    audit_max_mb: int = Field(default=50, ge=1, le=MAX_AUDIT_MB)
    audit_keep_files: int = Field(default=5, ge=0, le=MAX_AUDIT_KEEP_FILES)
    clients_reload_s: float = Field(default=5.0, gt=0, le=MAX_CLIENTS_RELOAD_S, allow_inf_nan=False)
    persona_file: Path | None = None
    quirks_file: Path | None = None
    log_format: Literal["json", "console"] = "json"
    log_level: LogLevel = LogLevel.INFO
    log_content: bool = False
    otlp_endpoint: str | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Read the constructor's arguments and nothing else (see the class docstring)."""
        del settings_cls, env_settings, dotenv_settings, file_secret_settings
        return (init_settings,)

    @model_validator(mode="before")
    @classmethod
    def _supervisor_ignores_the_standalone_keys(cls, data: object) -> object:
        # Dropped BEFORE validation, so that in supervisor mode both end up None and nothing
        # further down can connect to, or read a credential from, a place the Supervisor did not
        # choose.
        if not isinstance(data, dict):
            return data
        values = cast("dict[str, object]", data)
        if values.get("mode") != "supervisor":
            return values
        return {key: value for key, value in values.items() if key not in _SUPERVISOR_IGNORES}

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _split_a_comma_separated_list(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(item.strip() for item in value.split(",") if item.strip())
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _at_least_one_host(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or not all(item.strip() for item in value):
            raise ValueError("name at least one Host value, and no empty ones")
        return value

    @field_validator("bind_host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if not _is_loopback_literal(value):
            raise ValueError("v0.1 binds to a literal loopback address only (127.0.0.1 or ::1)")
        return value

    @field_validator("ha_url")
    @classmethod
    def _a_websocket_address_and_nothing_else(cls, value: str | None) -> str | None:
        if value is not None and not _is_plain_url(value, _WEBSOCKET_SCHEMES):
            raise ValueError(f"must be a ws:// or wss:// URL {_NOTHING_BUT_AN_ADDRESS}")
        return value

    @field_validator("otlp_endpoint")
    @classmethod
    def _an_http_address_and_nothing_else(cls, value: str | None) -> str | None:
        if value is not None and not _is_plain_url(value, _HTTP_SCHEMES):
            raise ValueError(f"must be an http:// or https:// URL {_NOTHING_BUT_AN_ADDRESS}")
        return value

    @model_validator(mode="after")
    def _standalone_names_its_home_assistant(self) -> Self:
        if self.mode == "standalone":
            required = {"ha_url": self.ha_url, "ha_token_file": self.ha_token_file}
            missing = sorted(key for key, value in required.items() if value is None)
            if missing:
                raise ValueError(f"standalone mode needs {' and '.join(missing)}")
        return self

    @property
    def ha_token_travels_in_clear(self) -> bool:
        """Whether the long-lived token crosses a network unencrypted on every connect.

        True for `ws://` to anything but this machine. It is allowed, because Home Assistant
        serves no TLS on a home network by default, and the composition root warns about it.
        """
        if self.ha_url is None:
            return False
        parts = urlsplit(self.ha_url)
        return parts.scheme == "ws" and not _is_loopback_literal(parts.hostname or "")


def _is_loopback_literal(host: str) -> bool:
    """Whether `host` is a loopback IP address.

    A NAME is not, "localhost" included: what it resolves to is decided elsewhere.
    """
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_plain_url(value: str, schemes: frozenset[str]) -> bool:
    """Whether `value` is `scheme://host[:port][/path]` of one of `schemes`, and nothing more.

    A URL is where a credential gets pasted by mistake (`user:password@`, `?access_token=`), and
    the settings are shown by `repr` and by dumps. So anything that could hold one is refused,
    and the refusal never repeats the value. A port that is not a port is refused here too,
    at start-up, instead of surfacing later as a connection that never comes up.
    """
    try:
        parts = urlsplit(value)
        port_is_usable = parts.port is None or parts.port > 0
    except ValueError:  # brackets that hold no address, or a port that is no number in range
        return False
    carries_more = parts.username is not None or parts.password is not None
    return (
        parts.scheme in schemes
        and bool(parts.hostname)
        and port_is_usable
        and not (carries_more or parts.query or parts.fragment)
    )

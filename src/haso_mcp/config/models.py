"""The server's settings model: every key of docs/CONTRACTS.md section 10, for both modes.

The token itself is never a setting, so it cannot turn up in a `repr`, a dump or a message.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal, Self, cast
from urllib.parse import urlsplit

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from haso_house.ports import LogLevel

ENV_PREFIX = "HASO_MCP_"
"""An environment variable `HASO_MCP_<KEY>` overrides the key of the settings file."""

MAX_BODY_BYTES_LIMIT = 1_048_576
"""The largest body cap that can be configured: a cap nobody can reach is not a cap."""

MAX_CLIENTS_RELOAD_S = 300.0
"""The slowest poll of clients.yaml. Revoking a key must take effect in minutes, never "never"."""

MAX_AUDIT_MB = 1024
"""The largest audit file: actuation fails closed when the log cannot be written to a full disk."""

MAX_AUDIT_KEEP_FILES = 100
"""The most rotated audit files that are kept, for the same reason."""

_SUPERVISOR_IGNORES = frozenset({"ha_url", "ha_token_file"})
_WEBSOCKET_SCHEMES = frozenset({"ws", "wss"})
_HTTP_SCHEMES = frozenset({"http", "https"})
_NOTHING_BUT_AN_ADDRESS = "with a host and no user, password, query or fragment"


class Settings(BaseSettings):
    """Everything an operator configures. Frozen, and unknown keys are refused.

    Constructed directly it reads nothing but its arguments; `load_settings` is the one reader of
    the environment.
    """

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="forbid", frozen=True)

    mode: Literal["standalone", "supervisor"]
    ha_url: str | None = None
    ha_token_file: Path | None = None
    ha_allow_cleartext: bool = Field(default=False, validate_default=True)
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
    household_file: Path | None = None
    log_format: Literal["json", "console"] = "json"
    log_level: LogLevel = LogLevel.INFO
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
        """Read the constructor's arguments and nothing else."""
        del settings_cls, env_settings, dotenv_settings, file_secret_settings
        return (init_settings,)

    @model_validator(mode="before")
    @classmethod
    def _supervisor_ignores_the_standalone_keys(cls, data: object) -> object:
        # Dropped before validation, so that in supervisor mode nothing further down can connect
        # to, or read a credential from, a place the Supervisor did not choose.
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
            raise ValueError("by design, only a literal loopback address: 127.0.0.1 or ::1")
        return value

    @field_validator("ha_url")
    @classmethod
    def _a_websocket_address_and_nothing_else(cls, value: str | None) -> str | None:
        if value is not None and not _is_plain_url(value, _WEBSOCKET_SCHEMES):
            raise ValueError(f"must be a ws:// or wss:// URL {_NOTHING_BUT_AN_ADDRESS}")
        return value

    @field_validator("ha_allow_cleartext")
    @classmethod
    def _no_token_in_clear_unless_allowed(cls, allowed: bool, info: ValidationInfo) -> bool:
        # Judged on THIS key, so the refusal names the setting that would lift it.
        if not allowed and _crosses_a_network_in_clear(info.data.get("ha_url")):
            raise ValueError(
                "ha_url would send the token unencrypted to another machine: use wss://, write "
                "localhost or 127.0.0.1 when Home Assistant runs on this machine, or set this "
                "to true on a network you trust"
            )
        return allowed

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
        """Whether the token crosses a network unencrypted: `ws://` to anything but this machine."""
        return _crosses_a_network_in_clear(self.ha_url)


def _crosses_a_network_in_clear(ha_url: object) -> bool:
    """Whether `ha_url` is `ws://` to anything but this machine.

    The name `localhost` (and nothing longer) counts as this machine here: it is how every Home
    Assistant document writes a same-box address. `bind_host` stays a literal address.
    """
    if not isinstance(ha_url, str):
        return False
    parts = urlsplit(ha_url)
    host = parts.hostname or ""  # lower-cased by `urlsplit`
    return parts.scheme == "ws" and host != "localhost" and not _is_loopback_literal(host)


def _is_loopback_literal(host: str) -> bool:
    """Whether `host` is a literal loopback IP address; a name, "localhost" included, is not."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_plain_url(value: str, schemes: frozenset[str]) -> bool:
    """Whether `value` is `scheme://host[:port][/path]` of one of `schemes`, and nothing more.

    User, password, query and fragment are refused because a credential gets pasted there.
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

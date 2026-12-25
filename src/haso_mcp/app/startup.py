"""Everything the server loads before it can start, and how each failure is reported.

Every failure becomes a `ConfigError`: one line that names the file and, for YAML, the line
number, and never quotes the file. An error from a YAML parser can quote a secret, so it is never
chained to the `ConfigError` either.
"""

from __future__ import annotations

import os
import pwd
from collections.abc import Callable
from pathlib import Path

import yaml

from haso_house import ha
from haso_house.audit import AUDIT_FILE, JsonlAuditLog
from haso_house.domain import HasoError, PolicyDocument
from haso_house.policy import PolicyDocumentError, PolicyDocumentParser
from haso_house.ports import Clock, ConfigSource, IdSource, Telemetry
from haso_house.telemetry import (
    ExportFailures,
    OtlpExtraMissingError,
    PrometheusMetrics,
    TelemetryFacade,
    build_tracer,
    configure_logging,
)
from haso_mcp.config import ConfigError, Settings, load_yaml, read_ha_token, unreadable

SERVICE_NAME = "haso-mcp"
"""The name traces are exported under."""


def config_error(source: ConfigSource, told: str, error: Exception) -> ConfigError:
    """A start-up failure as one line and the error's class name, never the error itself."""
    return ConfigError(source, told, error_type=type(error).__name__)


def build_telemetry(settings: Settings) -> tuple[Telemetry, Callable[[], bytes]]:
    """Logging, tracing and metrics, and what renders the `/metrics` page.

    Logging is configured first: the MCP SDK configures the root logger itself when a server is
    built before anybody else did, and its handler would print unredacted records.
    """
    logger = configure_logging(log_format=settings.log_format, level=settings.log_level)
    metrics = PrometheusMetrics()
    try:
        tracer = build_tracer(
            service_name=SERVICE_NAME,
            otlp_endpoint=settings.otlp_endpoint,
            on_export_failure=ExportFailures(logger, metrics).span_export_failed,
        )
    except OtlpExtraMissingError as error:  # its message names the extra to install
        raise config_error(ConfigSource.SETTINGS_FILE, str(error), error) from None
    return TelemetryFacade(logger, tracer, metrics), metrics.render


def data_file(settings: Settings, name: str) -> Path:
    """A file in `data_dir`, which must be writable now, or every actuation would fail closed.

    Raises:
        ConfigError: `data_dir` is missing or cannot be written.
    """
    if not os.access(settings.data_dir, os.W_OK | os.X_OK):
        told = f"data_dir {settings.data_dir} is missing or cannot be written"
        missing = not settings.data_dir.is_dir()
        cause = FileNotFoundError() if missing else PermissionError()
        raise config_error(ConfigSource.SETTINGS_FILE, told, cause)
    return settings.data_dir / name


class NotAsRootError(HasoError):
    """A command that writes for the server was run as root, whose files the server cannot use."""


def writable_by_the_server(settings: Settings, name: str) -> Path:
    """A file in `data_dir` that a COMMAND may write, beside the server.

    One root-owned file there, a lock file is enough, and the server that runs as its own user
    can write no audit record, so that it refuses to act.

    Raises:
        ConfigError: `data_dir` is missing or cannot be written.
        NotAsRootError: Run by root, in a directory that is another user's.
    """
    path = data_file(settings, name)
    owner = settings.data_dir.stat().st_uid
    if os.geteuid() == 0 and owner != 0:
        try:
            user = pwd.getpwuid(owner).pw_name
        except KeyError:  # a user of a container, or one that was deleted
            user = f"'#{owner}'"
        raise NotAsRootError(
            f"not as root: it would leave files in {settings.data_dir} that the server cannot use. "
            f"Run the same command with: sudo -u {user}"
        )
    return path


def open_audit_log(settings: Settings, clock: Clock, telemetry: Telemetry) -> JsonlAuditLog:
    """The audit trail, `audit.jsonl` in `data_dir`, rotated at the configured size."""
    return JsonlAuditLog(
        data_file(settings, AUDIT_FILE),
        telemetry,
        clock=clock,
        max_bytes=settings.audit_max_mb * 1024 * 1024,
        keep_files=settings.audit_keep_files,
    )


def load_policy(path: Path, telemetry: Telemetry) -> PolicyDocument:
    """Read and parse policy.yaml.

    Raises:
        ConfigError: The file cannot be read or is not a valid policy. The message names the
            file and the place, never a value.
    """
    try:
        return PolicyDocumentParser(telemetry).parse(load_yaml(path.read_bytes()))
    except PolicyDocumentError as error:
        failure = config_error(ConfigSource.POLICY_FILE, f"policy file {path}: {error}", error)
    except OSError as error:  # a typo in the path, a directory, another user's file
        told = f"policy file {path}: {unreadable(error)}"
        failure = config_error(ConfigSource.POLICY_FILE, told, error)
    except (ValueError, RecursionError, yaml.YAMLError) as error:
        mark = getattr(error, "problem_mark", None)  # the line number is said, the line never
        where = f" (near line {mark.line + 1})" if mark else ""
        told = f"policy file {path}: cannot be read as YAML, or a key is written twice{where}"
        failure = config_error(ConfigSource.POLICY_FILE, told, error)
    raise failure  # raised out here, so that a YAML error, which quotes the file, is not chained


def home_assistant_link(
    settings: Settings, transport: ha.WsTransport, clock: Clock, ids: IdSource, telemetry: Telemetry
) -> ha.WsHaLink:
    """The one connection to Home Assistant. The credential goes to the link and nowhere else."""
    link_settings = ha.LinkSettings(
        mode=settings.mode,
        url=settings.ha_url or "",
        token=read_ha_token(settings, os.environ),
    )
    return ha.WsHaLink(link_settings, transport, clock, ids, telemetry)

"""Structured log output: the structlog configuration, the redaction backstop, catalogue levels.

One line per event on standard error (standard out stays the command's own), JSON in production
and key-value text in development. Our lines and the records of libraries that use the standard
`logging` module pass the same processors, the redaction rules of docs/TELEMETRY.md section 6
among them. structlog's global configuration is never touched; the one process-wide thing owned
here is the root logger's handlers (see `configure_logging`).
"""

from __future__ import annotations

import io
import logging
import sys
from collections.abc import Buffer, Mapping, MutableMapping
from contextlib import suppress
from typing import Literal, TextIO, cast, override

import structlog
from structlog.typing import FilteringBoundLogger, Processor

from haso_house.ports import LOG_EVENTS, Exporter, LogEvent, LogLevel

type EventDict = MutableMapping[str, object]

SECRET_KEYS = frozenset({"authorization", "token", "key", "secret", "password", "request_state"})
"""Field names that are dropped from every line, at every level."""

CONTENT_KEYS = frozenset({"transcript", "text", "say"})
"""Field names that hold what a person or a third party said. Dropped unless `log_content`."""

ROOT_HANDLER_NAME = "haso_house.telemetry"
"""The name of the one handler `configure_logging` leaves on the root logger."""

# A longer string is a body, a blob or a sentence, not a field: only its length is logged.
_MAX_STRING_LENGTH = 256
_STDLIB_LEVELS: Mapping[LogLevel, int] = {
    LogLevel.DEBUG: logging.DEBUG,
    LogLevel.INFO: logging.INFO,
    LogLevel.WARNING: logging.WARNING,
    LogLevel.ERROR: logging.ERROR,
}
_LEADING_KEYS = ("timestamp", "level", "event")


def redact(logger: object, method_name: str, event_dict: EventDict) -> EventDict:
    """Drop secret and content keys and shorten long values: the structlog processor of rule 4.

    Keys are matched by their exact name, case-insensitively: `key_owner` is a legitimate field
    and `key` is not.
    """
    return _scrubbed(event_dict, SECRET_KEYS | CONTENT_KEYS)


def redacted_attributes(values: Mapping[str, object]) -> dict[str, object]:
    """Return a redacted COPY of span attributes. A span has no level: content keys always go."""
    kept = dict(values)
    _scrubbed(kept, SECRET_KEYS | CONTENT_KEYS)
    return kept


def write_event(
    logger: FilteringBoundLogger, event: LogEvent, fields: Mapping[str, object]
) -> None:
    """Write one line named `event` at the level the catalogue fixes: no caller picks one."""
    logger.log(_STDLIB_LEVELS[LOG_EVENTS[event].level], event.value, **fields)


def configure_logging(
    *, log_format: Literal["json", "console"], level: LogLevel, log_content: bool
) -> FilteringBoundLogger:
    """Build the process's logger and route the standard `logging` module through it.

    Call this FIRST, before any server object is constructed: the MCP SDK calls
    `logging.basicConfig` when its server is created, and that does nothing once the root logger
    has a handler. This function OWNS the root logger: it takes off every handler it finds (an
    earlier one would print the same records unredacted next to ours) and installs its own, so
    records from libraries are rendered and REDACTED like our own lines. Called late, or twice,
    it still ends with one handler. Run the HTTP server without a logging configuration of its
    own, so that its records reach the root logger.

    Args:
        log_format: `json` for one JSON object per line, `console` for key-value text.
        level: Lines below it are not written, whatever level a library set on its own logger.
        log_content: Let `transcript`, `text` and `say` through on DEBUG lines. Secrets are
            dropped regardless.

    Returns:
        The logger to hand to `TelemetryFacade`.
    """
    # TextIOBase has everything a log stream needs; typing.TextIO merely cannot express that.
    stream = cast("TextIO", _StandardError())
    shared: list[Processor] = [
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _summarise_exception,
        _redact_keeping_debug_content if log_content else redact,
    ]
    rendering = _rendering(log_format, stream)
    wrapped = structlog.wrap_logger(
        structlog.WriteLogger(stream),
        processors=[*shared, *rendering],
        wrapper_class=structlog.make_filtering_bound_logger(_STDLIB_LEVELS[level]),
        context_class=dict,
        cache_logger_on_first_use=False,
    )
    logger = cast("FilteringBoundLogger", wrapped.bind())
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[structlog.stdlib.add_logger_name, *shared],
        processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *rendering],
    )
    handler = _LibraryLogHandler(stream, logger)
    handler.setFormatter(formatter)
    _own_the_root_logger(handler, _STDLIB_LEVELS[level])
    return logger


def _redact_keeping_debug_content(
    logger: object, method_name: str, event_dict: EventDict
) -> EventDict:
    """`redact` when `log_content` is on: a debug line keeps its content keys, never a secret."""
    dropped = SECRET_KEYS if method_name == "debug" else SECRET_KEYS | CONTENT_KEYS
    return _scrubbed(event_dict, dropped)


def _summarise_exception(logger: object, method_name: str, event_dict: EventDict) -> EventDict:
    """Keep a logged exception's class name; keep its traceback on debug lines only (rule 5).

    An exception message can quote anything: an entity name, a URL with a credential.
    """
    exc_info = event_dict.get("exc_info")
    error = _exception_in(exc_info)
    if error is not None:
        event_dict.setdefault("error_type", type(error).__name__)
    if method_name != "debug" or error is None:
        event_dict.pop("exc_info", None)
    return event_dict


class _StandardError(io.TextIOBase):
    """Standard error as it is when a line is written, not as it was when logging was configured.

    A logger that holds on to the stream object outlives whatever replaces `sys.stderr` later (a
    test's capture, a supervisor re-opening the output) and then writes to a closed file.
    """

    def write(self, s: str, /) -> int:
        return sys.stderr.write(s)

    def flush(self) -> None:
        sys.stderr.flush()

    def isatty(self) -> bool:
        return sys.stderr.isatty()


class _LibraryLogHandler(logging.StreamHandler[TextIO]):
    """The root handler: a library's record goes through the shared processors to the stream.

    The stock handler answers a record it cannot format (bad arguments, a processor bug) by
    printing the record's raw message and arguments to standard error, past every processor.
    This one says that a line was lost, and nothing of what the line held.
    """

    def __init__(self, stream: TextIO, logger: FilteringBoundLogger) -> None:
        super().__init__(stream)
        self._logger = logger

    @override
    def handleError(self, record: logging.LogRecord) -> None:
        fields = {
            "exporter": Exporter.LOGS.value,
            "error_type": type(sys.exc_info()[1]).__name__,
        }
        # The stream itself may be what failed, and then there is nowhere left to say so.
        with suppress(Exception):
            write_event(self._logger, LogEvent.TELEMETRY_EXPORT_FAILED, fields)


def _rendering(log_format: Literal["json", "console"], stream: TextIO) -> list[Processor]:
    if log_format == "json":
        # A debug line's traceback becomes text AFTER redaction: it is longer than any field.
        return [
            structlog.processors.format_exc_info,
            _leading_keys_first,
            structlog.processors.JSONRenderer(),
        ]
    # The plain formatter on purpose: the default one prints local variables when `rich` is there.
    console = structlog.dev.ConsoleRenderer(
        colors=stream.isatty(), exception_formatter=structlog.dev.plain_traceback
    )
    return [console]


def _own_the_root_logger(handler: logging.Handler, level: int) -> None:
    handler.set_name(ROOT_HANDLER_NAME)
    # The root logger's level is skipped by a logger that has a level of its own (the HTTP
    # server sets one on each of its loggers); the handler's level is asked about every record.
    handler.setLevel(level)
    root = logging.getLogger()
    # Taken off, not closed: whoever installed a handler may still hold it.
    for previous in list(root.handlers):
        root.removeHandler(previous)
    root.addHandler(handler)
    root.setLevel(level)


def _leading_keys_first(logger: object, method_name: str, event_dict: EventDict) -> EventDict:
    leading = {key: event_dict[key] for key in _LEADING_KEYS if key in event_dict}
    return {**leading, **event_dict}


def _scrubbed(event_dict: EventDict, dropped: frozenset[str]) -> EventDict:
    for name in [name for name in event_dict if name.lower() in dropped]:
        del event_dict[name]
    for name, value in event_dict.items():
        # `exc_info` is not a field: `_summarise_exception` decides what becomes of it.
        if name != "exc_info":
            event_dict[name] = _scrubbed_value(value, dropped)
    return event_dict


def _scrubbed_value(value: object, dropped: frozenset[str]) -> object:
    """`value` with long strings and bytes as their length, and nested `dropped` keys gone."""
    if isinstance(value, str):
        return value if len(value) <= _MAX_STRING_LENGTH else f"<{len(value)} characters>"
    if isinstance(value, Buffer):
        return f"<{memoryview(value).nbytes} bytes>"
    if isinstance(value, Mapping):
        items = cast("Mapping[object, object]", value).items()
        return {
            key: _scrubbed_value(item, dropped)
            for key, item in items
            if str(key).lower() not in dropped
        }
    if isinstance(value, list | tuple):
        return [_scrubbed_value(item, dropped) for item in cast("list[object]", value)]
    return value


def _exception_in(exc_info: object) -> BaseException | None:
    if isinstance(exc_info, BaseException):
        return exc_info
    if isinstance(exc_info, tuple):
        found = cast("tuple[object, ...]", exc_info)[1:2]
        return found[0] if found and isinstance(found[0], BaseException) else None
    return sys.exc_info()[1] if exc_info is True else None

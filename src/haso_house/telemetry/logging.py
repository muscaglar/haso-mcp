"""Structured log output: the structlog configuration, the redaction backstop, catalogue levels.

One line per event, JSON in production and key-value on a console in development, written to
standard error so that a command's own output on standard out stays clean. Every line, whether it
comes from this project or from a library that uses the standard `logging` module, passes the same
processors, and the redaction rules of docs/TELEMETRY.md section 6 are two of them.

Nothing here touches structlog's global configuration: `configure_logging` returns the logger, and
the composition root hands it to the facade. The one process-wide thing it does is to own the
standard root logger's handlers, which is the point (see `configure_logging`).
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

from haso_house.ports.telemetry_events import LOG_EVENTS, LogEvent, LogLevel
from haso_house.ports.telemetry_labels import Exporter

type EventDict = MutableMapping[str, object]

SECRET_KEYS = frozenset({"authorization", "token", "key", "secret", "password", "request_state"})
"""Field names that are dropped from every line, at every level."""

CONTENT_KEYS = frozenset({"transcript", "text", "say"})
"""Field names that hold what a person or a third party said. Dropped unless `log_content`."""

MAX_STRING_LENGTH = 256
"""A longer string is a body, a blob or a sentence, not a field: only its length is logged."""

_STDLIB_LEVELS: Mapping[LogLevel, int] = {
    LogLevel.DEBUG: logging.DEBUG,
    LogLevel.INFO: logging.INFO,
    LogLevel.WARNING: logging.WARNING,
    LogLevel.ERROR: logging.ERROR,
}
_LEADING_KEYS = ("timestamp", "level", "event")
ROOT_HANDLER_NAME = "haso_house.telemetry"
"""The name of the one handler `configure_logging` leaves on the root logger."""


def redact(logger: object, method_name: str, event_dict: EventDict) -> EventDict:
    """Drop secret and content keys and shorten long values: the backstop of redaction rule 4.

    A structlog processor. It is a backstop, not a licence: code must not pass such values in the
    first place, and the recording test double refuses them. Keys are matched by their exact
    name, case-insensitively, because `key_owner` is a legitimate field and `key` is not.
    """
    return _scrubbed(event_dict, SECRET_KEYS | CONTENT_KEYS)


def redacted(values: Mapping[str, object]) -> dict[str, object]:
    """`redact` for values that are not a log line: span attributes leave the process too.

    There is no level to be lenient at, so the content keys are dropped whatever `log_content`.
    The mapping handed in is left as it was.
    """
    kept = dict(values)
    _scrubbed(kept, SECRET_KEYS | CONTENT_KEYS)
    return kept


def redact_keeping_debug_content(
    logger: object, method_name: str, event_dict: EventDict
) -> EventDict:
    """`redact`, except that a debug line keeps its content keys (rule 3, `log_content` on).

    Secrets are dropped at every level whatever the setting, and long values are still shortened.
    """
    dropped = SECRET_KEYS if method_name == "debug" else SECRET_KEYS | CONTENT_KEYS
    return _scrubbed(event_dict, dropped)


def summarise_exception(logger: object, method_name: str, event_dict: EventDict) -> EventDict:
    """Keep a logged exception's class name; keep its traceback on debug lines only (rule 5).

    An exception message can quote anything (an entity name, a Home Assistant error, a URL with
    a credential), so lines that operators collect carry `error_type` and nothing else.
    """
    exc_info = event_dict.get("exc_info")
    error = _exception_in(exc_info)
    if error is not None:
        event_dict.setdefault("error_type", type(error).__name__)
    if method_name != "debug" or error is None:
        event_dict.pop("exc_info", None)
    return event_dict


class EventLog:
    """Writes catalogue events at the level the catalogue fixes, so that no caller picks one."""

    def __init__(self, logger: FilteringBoundLogger) -> None:
        self._write_at = {
            LogLevel.DEBUG: logger.debug,
            LogLevel.INFO: logger.info,
            LogLevel.WARNING: logger.warning,
            LogLevel.ERROR: logger.error,
        }

    def write(self, event: LogEvent, fields: Mapping[str, object]) -> None:
        """Write one line named `event` with `fields`. Raises whatever the logger raises."""
        self._write_at[LOG_EVENTS[event].level](event.value, **fields)


def configure_logging(
    *, log_format: Literal["json", "console"], level: LogLevel, log_content: bool
) -> FilteringBoundLogger:
    """Build the process's logger and route the standard `logging` module through it.

    Call this FIRST, before any server object is constructed. The MCP SDK calls
    `logging.basicConfig` when its server is created, which would install its own handler, with
    tracebacks and local variables, on the root logger. `basicConfig` does nothing when the root
    logger already has a handler, and this function installs one: records from libraries (the
    SDK, the HTTP server, OpenTelemetry) are then rendered and REDACTED exactly like our own
    lines.

    It OWNS the root logger: every handler found there is taken off, as `basicConfig(force=True)`
    would, because a handler installed earlier prints the same records unredacted next to ours.
    Called in the wrong order, or twice, it therefore still ends with one handler and one
    redacted line per record. Run the HTTP server without its own logging configuration so that
    its records reach the root logger.

    Args:
        log_format: `json` for one JSON object per line, `console` for aligned key-value text.
        level: Lines below this level are not written, ours and the libraries' alike, whatever
            level a library has set on its own logger.
        log_content: Let `transcript`, `text` and `say` through on DEBUG lines. No event of v0.1
            carries any, so this changes nothing yet; secrets are dropped regardless.

    Returns:
        The logger to hand to `TelemetryFacade`.
    """
    # TextIOBase has everything a log stream needs; typing.TextIO merely cannot express that.
    stream = cast("TextIO", _StandardError())
    shared: list[Processor] = [
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        summarise_exception,
        redact_keeping_debug_content if log_content else redact,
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
    handler = _LibraryLogHandler(stream, EventLog(logger))
    handler.setFormatter(formatter)
    _own_the_root_logger(handler, _STDLIB_LEVELS[level])
    return logger


class _StandardError(io.TextIOBase):
    """Standard error as it is when a line is written, not as it was when logging was configured.

    A logger that holds on to the stream object outlives whatever replaces `sys.stderr` later (a
    test's capture, a supervisor re-opening the output) and then writes to a closed file.
    """

    def write(self, s: str, /) -> int:
        """Write `s` to the current standard error."""
        return sys.stderr.write(s)

    def flush(self) -> None:
        """Flush the current standard error."""
        sys.stderr.flush()

    def isatty(self) -> bool:
        """Whether the current standard error is a terminal (colours are only used on one)."""
        return sys.stderr.isatty()


class _LibraryLogHandler(logging.StreamHandler[TextIO]):
    """The root handler: a library's record goes through the shared processors to the stream.

    The stock handler answers a record it cannot format (bad arguments, a processor bug) by
    printing the record's raw message and arguments to standard error, past every processor.
    This one says that a line was lost, and nothing of what the line held.
    """

    def __init__(self, stream: TextIO, failures: EventLog) -> None:
        super().__init__(stream)
        self._failures = failures

    @override
    def handleError(self, record: logging.LogRecord) -> None:
        """Report the lost record as `telemetry.export.failed`, with the error's class only."""
        fields = {
            "exporter": Exporter.LOGS.value,
            "error_type": type(sys.exc_info()[1]).__name__,
        }
        # The stream itself may be what failed, and then there is nowhere left to say so.
        with suppress(Exception):
            self._failures.write(LogEvent.TELEMETRY_EXPORT_FAILED, fields)


def _rendering(log_format: Literal["json", "console"], stream: TextIO) -> list[Processor]:
    if log_format == "json":
        # A traceback that survived `summarise_exception` belongs to a debug line; it is turned
        # into text after redaction, because a traceback is always longer than a field may be.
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
        # `exc_info` is not a field: `summarise_exception` decides what becomes of it.
        if name != "exc_info":
            event_dict[name] = _shortened(value, dropped)
    return event_dict


def _shortened(value: object, dropped: frozenset[str]) -> object:
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING_LENGTH else f"<{len(value)} characters>"
    if isinstance(value, Buffer):
        return f"<{memoryview(value).nbytes} bytes>"
    if isinstance(value, Mapping):
        items = cast("Mapping[object, object]", value).items()
        return {
            key: _shortened(item, dropped) for key, item in items if str(key).lower() not in dropped
        }
    if isinstance(value, list | tuple):
        return [_shortened(item, dropped) for item in cast("list[object]", value)]
    return value


def _exception_in(exc_info: object) -> BaseException | None:
    if isinstance(exc_info, BaseException):
        return exc_info
    if isinstance(exc_info, tuple):
        found = cast("tuple[object, ...]", exc_info)[1:2]
        return found[0] if found and isinstance(found[0], BaseException) else None
    return sys.exc_info()[1] if exc_info is True else None

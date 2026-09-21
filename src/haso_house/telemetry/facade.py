"""The production `Telemetry`: structlog, OpenTelemetry and Prometheus behind the one port.

It fails open: what a telemetry library raises is counted and logged here, never raised to the
caller. Catalogue names and field types are not checked here; the recording double does that.
"""

from __future__ import annotations

from collections.abc import Buffer, Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from contextvars import ContextVar, Token
from enum import Enum
from types import MappingProxyType
from typing import cast

from opentelemetry import context as otel_context
from opentelemetry import trace
from structlog.typing import FilteringBoundLogger

from haso_house.ports import (
    LOG_EVENTS,
    ErrorEvent,
    Exporter,
    LabelValue,
    LogEvent,
    LogLevel,
    MetricName,
    Span,
    SpanName,
    TelemetryValue,
    label_text,
)
from haso_house.telemetry.logging import redacted_attributes, write_event
from haso_house.telemetry.metrics import PrometheusMetrics

type _AttributeValue = str | bool | int | float | Sequence[str]
type _Guard = Callable[[Exporter], AbstractContextManager[None]]

_NO_CONTEXT: Mapping[str, str] = MappingProxyType({})
_ERROR_TYPE_ATTRIBUTE = "error.type"


class ExportFailures:
    """Where a failed telemetry pipeline is written down: one counter, one log line."""

    def __init__(self, logger: FilteringBoundLogger, metrics: PrometheusMetrics) -> None:
        self._logger = logger
        self._metrics = metrics

    def record(
        self,
        exporter: Exporter,
        error_type: str,
        context: Mapping[str, str] = _NO_CONTEXT,
        *,
        repeated: bool = False,
    ) -> None:
        """Count a failure of `exporter` and log it; a `repeated` one is only counted.

        Never raises: each half is guarded, so a broken logger still leaves the count.
        """
        with suppress(Exception):
            self._metrics.count(MetricName.TELEMETRY_EXPORT_FAILURES, 1.0, {"exporter": exporter})
        if repeated:
            return
        with suppress(Exception):
            fields = {**context, "exporter": exporter.value, "error_type": error_type}
            write_event(self._logger, LogEvent.TELEMETRY_EXPORT_FAILED, fields)

    def span_export_failed(self, error_type: str, repeated: bool) -> None:
        """The hook `build_tracer` takes: a collector that stays down is logged once."""
        self.record(Exporter.TRACES, error_type, repeated=repeated)


class TelemetryFacade:
    """Implements `haso_house.ports.Telemetry` for production. Never raises."""

    def __init__(
        self, logger: FilteringBoundLogger, tracer: trace.Tracer, metrics: PrometheusMetrics
    ) -> None:
        self._logger = logger
        self._tracer = tracer
        self._metrics = metrics
        self._failures = ExportFailures(logger, metrics)
        self._context: ContextVar[Mapping[str, str]] = ContextVar(
            "haso_telemetry_context", default=_NO_CONTEXT
        )

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        """Write one log line at the catalogue's level, with the bound context.

        An error-level event is also counted, so that each of them can raise an alert. The
        count has its own guard: a log pipeline that is down does not cost it.
        """
        with self._failing_open(Exporter.LOGS):
            write_event(self._logger, event, _exportable({**self._context.get(), **fields}))
        with self._failing_open(Exporter.METRICS):
            if LOG_EVENTS[event].level is LogLevel.ERROR:
                labels = {"event": ErrorEvent(event.value)}
                self._metrics.count(MetricName.ERROR_EVENTS, 1.0, labels)

    @contextmanager
    def span(self, name: SpanName, /, **attributes: TelemetryValue) -> Generator[Span]:
        """Open a span under the current one, carrying the bound context as attributes.

        An exception is recorded by class name, never its message; cancellation passes unmarked.
        """
        span = self._open_span(name, attributes)
        try:
            yield span
        except Exception as error:
            span.fail(type(error).__name__)
            raise
        finally:
            span.close()

    def count(self, metric: MetricName, amount: float = 1.0, /, **labels: LabelValue) -> None:
        """Add `amount` to a counter."""
        with self._failing_open(Exporter.METRICS):
            self._metrics.count(metric, amount, labels)

    def observe(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Record one value in a histogram."""
        with self._failing_open(Exporter.METRICS):
            self._metrics.observe(metric, value, labels)

    def gauge(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Set a gauge."""
        with self._failing_open(Exporter.METRICS):
            self._metrics.gauge(metric, value, labels)

    @contextmanager
    def bound(self, **context: str) -> Generator[None]:
        """Bind context identifiers for the enclosed block, this task and the tasks it starts."""
        token = self._context.set(MappingProxyType({**self._context.get(), **context}))
        try:
            yield
        finally:
            # A block left by another task than the one that entered it (an abandoned async
            # generator) cannot be reset there, and need not be: nothing was bound in that task.
            with self._failing_open(Exporter.LOGS):
                self._context.reset(token)

    def _open_span(self, name: SpanName, attributes: Mapping[str, TelemetryValue]) -> _OpenSpan:
        with self._failing_open(Exporter.TRACES):
            # Never entered as a context manager: OpenTelemetry's own exit would record the
            # exception WITH its message. `span()` marks the failure itself, class name only.
            started = self._tracer.start_span(
                name.value, attributes=_span_attributes({**self._context.get(), **attributes})
            )
            token = otel_context.attach(trace.set_span_in_context(started))
            return _OpenSpan(started, token, self._failing_open)
        return _OpenSpan(trace.INVALID_SPAN, None, self._failing_open)

    @contextmanager
    def _failing_open(self, exporter: Exporter) -> Generator[None]:
        """Nothing a telemetry library raises inside this block gets out of it."""
        try:
            yield
        except Exception as error:
            self._failures.record(exporter, type(error).__name__, self._context.get())


class _OpenSpan:
    """The `Span` handed to the code inside `TelemetryFacade.span`. Every step is guarded."""

    def __init__(
        self, span: trace.Span, token: Token[otel_context.Context] | None, guard: _Guard
    ) -> None:
        self._span = span
        self._token = token
        self._guard = guard

    def set(self, **attributes: TelemetryValue) -> None:
        """Add attributes learned while the work ran."""
        with self._guard(Exporter.TRACES):
            self._span.set_attributes(_span_attributes(attributes))

    def fail(self, error_type: str) -> None:
        """Mark the span failed with the class name of what passed through it."""
        with self._guard(Exporter.TRACES):
            self._span.set_attribute(_ERROR_TYPE_ATTRIBUTE, error_type)
            self._span.set_status(trace.Status(trace.StatusCode.ERROR, error_type))

    def close(self) -> None:
        """Make the parent span current again and end this one."""
        with self._guard(Exporter.TRACES):
            if self._token is not None:
                otel_context.detach(self._token)
            self._span.end()


def _exportable(values: Mapping[str, TelemetryValue]) -> dict[str, _AttributeValue | None]:
    """Port values as a log line carries them. None stays, so an event keeps the same keys."""
    return {name: _exported(value) for name, value in values.items()}


def _span_attributes(values: Mapping[str, TelemetryValue]) -> dict[str, _AttributeValue]:
    """Port values as redacted span attributes. None is left out: OpenTelemetry has no null."""
    kept = redacted_attributes(_exportable(values))
    # Redaction drops keys and shortens strings: what is left is still an attribute value.
    return {
        name: cast("_AttributeValue", value) for name, value in kept.items() if value is not None
    }


def _exported(value: object) -> _AttributeValue | None:
    """Turn whatever was passed into something every exporter can carry, without raising.

    Typed `object` on purpose: a value of the wrong type costs that one field, never the line.
    """
    if isinstance(value, Enum):
        return label_text(value)
    if value is None or isinstance(value, str | bool | int | float):
        return value
    if isinstance(value, Buffer):
        return f"<{memoryview(value).nbytes} bytes>"
    if isinstance(value, Sequence):
        return [str(_exported(item)) for item in cast("Sequence[object]", value)]
    return f"<unsupported {type(value).__name__}>"

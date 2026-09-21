"""The production `Telemetry`: structlog, OpenTelemetry and Prometheus behind the one port.

Two promises shape this module. It FAILS OPEN: whatever a logger, a span processor or a metric
raises is caught here, counted and logged as `telemetry.export.failed`, and never reaches the
code being observed. And it is TIME-BOUNDED: every call is synchronous and local (a line to
standard error, a span in memory, a number in a registry); spans leave the process on the batch
exporter's own thread (see `tracing`), so no call here waits on a network.

It does not enforce the catalogue's names and field types. That is the job of the strict
recording double every work package tests with; in production a slip must cost a field, not a
request. What it does keep in production are the rules that protect people and the process: the
redaction backstop on log lines AND span attributes, and the label types that bound the metrics.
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

from haso_house.ports.telemetry import Span, TelemetryValue
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_labels import Exporter
from haso_house.ports.telemetry_metrics import LabelValue, MetricName, label_text
from haso_house.telemetry.logging import EventLog, redacted
from haso_house.telemetry.metrics import PrometheusMetrics

type _AttributeValue = str | bool | int | float | Sequence[str]
type _Guard = Callable[[Exporter], AbstractContextManager[None]]

_NO_CONTEXT: Mapping[str, str] = MappingProxyType({})
_ERROR_TYPE_ATTRIBUTE = "error.type"


class ExportFailures:
    """Where a failed telemetry pipeline is written down: one counter, one log line.

    The facade reports its own failures here. The composition root builds a second one for the
    span exporter's thread: `build_tracer(on_export_failure=failures.span_export_failed)`.
    """

    def __init__(self, logger: FilteringBoundLogger, metrics: PrometheusMetrics) -> None:
        self._log = EventLog(logger)
        self._metrics = metrics

    def record(
        self,
        exporter: Exporter,
        error_type: str,
        context: Mapping[str, str] = _NO_CONTEXT,
        *,
        repeated: bool = False,
    ) -> None:
        """Count that `exporter` failed with an error of class `error_type`, and log it.

        A `repeated` failure is counted and not logged: the counter is where a lasting outage
        is watched, and a warning every few seconds would bury every other warning.

        Never raises: the pipeline that failed may be the one needed to say so, and then the
        other one still gets its half of the report. `context` is the bound context, if any.
        """
        with suppress(Exception):
            self._metrics.count(MetricName.TELEMETRY_EXPORT_FAILURES, 1.0, {"exporter": exporter})
        if repeated:
            return
        with suppress(Exception):
            fields = {**context, "exporter": exporter.value, "error_type": error_type}
            self._log.write(LogEvent.TELEMETRY_EXPORT_FAILED, fields)

    def span_export_failed(self, error_type: str, repeated: bool) -> None:
        """The hook `build_tracer` takes: a collector that stays down is logged once."""
        self.record(Exporter.TRACES, error_type, repeated=repeated)


class TelemetryFacade:
    """Implements `haso_house.ports.telemetry.Telemetry` for production. Never raises."""

    def __init__(
        self, logger: FilteringBoundLogger, tracer: trace.Tracer, metrics: PrometheusMetrics
    ) -> None:
        self._log = EventLog(logger)
        self._tracer = tracer
        self._metrics = metrics
        self._failures = ExportFailures(logger, metrics)
        self._context: ContextVar[Mapping[str, str]] = ContextVar(
            "haso_telemetry_context", default=_NO_CONTEXT
        )

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        """Write one log line at the catalogue's level, with the bound context."""
        with self._failing_open(Exporter.LOGS):
            self._log.write(event, _log_fields({**self._context.get(), **fields}))

    @contextmanager
    def span(self, name: SpanName, /, **attributes: TelemetryValue) -> Generator[Span]:
        """Open a span under the current one, carrying the bound context as attributes.

        An exception marks the span failed with its class name only (never its message) and is
        re-raised untouched. Cancellation is not an `Exception`, so it passes unmarked.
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
            # generator, closed by whoever collects it) cannot be reset there, and need not be:
            # nothing was bound in that task. The work's own outcome must survive either way.
            with self._failing_open(Exporter.LOGS):
                self._context.reset(token)

    def _open_span(self, name: SpanName, attributes: Mapping[str, TelemetryValue]) -> _OpenSpan:
        with self._failing_open(Exporter.TRACES):
            started = self._tracer.start_span(
                name.value,
                attributes=_span_attributes({**self._context.get(), **attributes}),
                record_exception=False,
                set_status_on_exception=False,
            )
            token = otel_context.attach(trace.set_span_in_context(started))
            return _OpenSpan(started, token, self._failing_open)
        return _OpenSpan(trace.INVALID_SPAN, None, self._failing_open)

    @contextmanager
    def _failing_open(self, exporter: Exporter) -> Generator[None]:
        """THE guard: nothing a telemetry library raises inside this block gets out of it."""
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
        """Make the parent span current again and end this one, each even if the other fails."""
        with self._guard(Exporter.TRACES):
            if self._token is not None:
                otel_context.detach(self._token)
        with self._guard(Exporter.TRACES):
            self._span.end()


def _log_fields(values: Mapping[str, TelemetryValue]) -> dict[str, _AttributeValue | None]:
    """Port values as a log line carries them. None stays, so an event keeps the same keys.

    The logger's own processors redact them afterwards (see `logging.redact`).
    """
    return {name: _exported(value) for name, value in values.items()}


def _span_attributes(values: Mapping[str, TelemetryValue]) -> dict[str, _AttributeValue]:
    """Port values as span attributes, past the same backstop as a log line.

    A span travels further than a line on standard error, to a collector on the network, and
    no processor stands behind it. OpenTelemetry has no null, so None is left out.
    """
    kept = redacted({name: _exported(value) for name, value in values.items()})
    # Redaction drops keys and shortens strings: what is left is still an attribute value.
    return {
        name: cast("_AttributeValue", value) for name, value in kept.items() if value is not None
    }


def _exported(value: object) -> _AttributeValue | None:
    """Turn whatever was passed into something every exporter can carry, without raising.

    An enum becomes the text the catalogue exports it as, the same text a label gets. The
    parameter is `object` on purpose: the port's type is a promise by the caller, and a broken
    promise must cost this one field (bytes become their length, a stranger its class name),
    never the whole line.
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

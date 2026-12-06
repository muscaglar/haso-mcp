"""A `Telemetry` that remembers everything and enforces the catalogue.

Unlike production telemetry it fails LOUDLY: an undeclared log field, span attribute, metric label
or context key raises `TelemetryContractError`.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType

from haso_house.ports import (
    LOG_EVENTS,
    ErrorEvent,
    EvidenceVerdict,
    LabelValue,
    LogEvent,
    LogLevel,
    MetricKind,
    MetricName,
    SpanName,
    TelemetryValue,
    check_context,
    check_event,
    check_metric,
    check_span,
    label_text,
)

_EMPTY: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class RecordedEvent:
    """One log line: name, catalogue level, fields, and the context bound when it was written."""

    event: LogEvent
    level: LogLevel
    fields: Mapping[str, TelemetryValue]
    context: Mapping[str, str]


@dataclass(slots=True)
class RecordedSpan:
    """One span. `error_type` is the exception type that passed through it, if any.

    `parent` is the span that was current when this one opened; `finished` turns True on exit.
    """

    name: SpanName
    attributes: dict[str, TelemetryValue]
    context: Mapping[str, str]
    parent: RecordedSpan | None = None
    error_type: str | None = None
    finished: bool = False

    def set(self, **attributes: TelemetryValue) -> None:
        """Add attributes; only names the catalogue declares for this span are accepted."""
        check_span(self.name, attributes)
        self.attributes.update(attributes)


@dataclass(frozen=True, slots=True)
class RecordedMetric:
    """One metric update, with its labels already rendered as exported text."""

    metric: MetricName
    kind: MetricKind
    value: float
    labels: Mapping[str, str]


@dataclass(slots=True)
class RecordingTelemetry:
    """The test double for the `Telemetry` port. Not thread-safe; one per test."""

    events: list[RecordedEvent] = field(default_factory=list[RecordedEvent])
    spans: list[RecordedSpan] = field(default_factory=list[RecordedSpan])
    metrics: list[RecordedMetric] = field(default_factory=list[RecordedMetric])
    _context: ContextVar[Mapping[str, str]] = field(
        default_factory=lambda: ContextVar("recording_telemetry_context", default=_EMPTY)
    )
    _current: ContextVar[RecordedSpan | None] = field(
        default_factory=lambda: ContextVar("recording_telemetry_span", default=None)
    )

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        """Record one log line after checking its fields, and count it when it is an error."""
        check_event(event, fields)
        level = LOG_EVENTS[event].level
        self.events.append(RecordedEvent(event, level, dict(fields), self._context.get()))
        if level is LogLevel.ERROR:
            self.count(MetricName.ERROR_EVENTS, event=ErrorEvent(event.value))

    @contextmanager
    def span(self, name: SpanName, /, **attributes: TelemetryValue) -> Generator[RecordedSpan]:
        """Record a span, its nesting, and the type of any exception that passes through it."""
        check_span(name, attributes)
        span = RecordedSpan(name, dict(attributes), self._context.get(), self._current.get())
        self.spans.append(span)
        token = self._current.set(span)
        try:
            yield span
        except Exception as error:
            span.error_type = type(error).__name__
            raise
        finally:
            span.finished = True
            self._current.reset(token)

    def count(self, metric: MetricName, amount: float = 1.0, /, **labels: LabelValue) -> None:
        """Record a counter increment after checking instrument and labels."""
        self._record(metric, MetricKind.COUNTER, amount, labels)

    def observe(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Record a histogram observation after checking instrument and labels."""
        self._record(metric, MetricKind.HISTOGRAM, value, labels)

    def gauge(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Record a gauge value after checking instrument and labels."""
        self._record(metric, MetricKind.GAUGE, value, labels)

    @contextmanager
    def bound(self, **context: str) -> Generator[None]:
        """Bind context identifiers for the enclosed block; keys must be `ContextKey` values."""
        check_context(context)
        token = self._context.set(MappingProxyType({**self._context.get(), **context}))
        try:
            yield
        finally:
            self._context.reset(token)

    def events_named(self, event: LogEvent) -> list[RecordedEvent]:
        """Return the recorded log lines with this name, in order."""
        return [recorded for recorded in self.events if recorded.event is event]

    def spans_named(self, name: SpanName) -> list[RecordedSpan]:
        """Return the recorded spans with this name, in the order they were opened."""
        return [span for span in self.spans if span.name is name]

    def evidence_verdicts(self, verdict: EvidenceVerdict | None = None) -> int:
        """How many presses were judged, from the log: all of them, or those of one verdict."""
        accepted = self.events_named(LogEvent.WITNESS_EVIDENCE_ACCEPTED)
        rejected = self.events_named(LogEvent.WITNESS_EVIDENCE_REJECTED)
        judged = [EvidenceVerdict.ACCEPTED] * len(accepted)
        judged += [EvidenceVerdict(event.fields["verdict"]) for event in rejected]
        return len(judged) if verdict is None else judged.count(verdict)

    def total(self, metric: MetricName, **labels: LabelValue) -> float:
        """Sum the recorded values of `metric` whose labels include all of `labels`."""
        wanted = {name: label_text(value) for name, value in labels.items()}
        return sum(
            recorded.value
            for recorded in self.metrics
            if recorded.metric is metric and wanted.items() <= recorded.labels.items()
        )

    def last(self, metric: MetricName, **labels: LabelValue) -> float | None:
        """Return the most recent value of `metric` with these labels; None if never set."""
        wanted = {name: label_text(value) for name, value in labels.items()}
        for recorded in reversed(self.metrics):
            if recorded.metric is metric and wanted.items() <= recorded.labels.items():
                return recorded.value
        return None

    def at_or_above(self, level: LogLevel) -> list[RecordedEvent]:
        """Return the log lines at `level` or worse."""
        order = list(LogLevel)
        return [r for r in self.events if order.index(r.level) >= order.index(level)]

    def _record(
        self, metric: MetricName, kind: MetricKind, value: float, labels: Mapping[str, LabelValue]
    ) -> None:
        check_metric(metric, kind, labels)
        rendered = {name: label_text(label) for name, label in labels.items()}
        self.metrics.append(RecordedMetric(metric, kind, value, rendered))

"""What the telemetry tests share: a facade over in-memory sinks, and real logging read back.

`wire` builds a production facade whose log lines are captured as event dictionaries before
rendering, whose spans go to OpenTelemetry's in-memory exporter, and whose metrics are read back
from the scrape text, the way an operator's Prometheus would read them. `configured` sets up the
REAL log pipeline instead, and `json_lines` reads what it wrote to standard error.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import pytest
import structlog
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client.parser import text_string_to_metric_families
from prometheus_client.samples import Sample
from structlog.testing import LogCapture
from structlog.typing import FilteringBoundLogger, Processor

from haso_house.ports.telemetry_events import LogLevel
from haso_house.ports.telemetry_metrics import LabelValue, MetricName
from haso_house.telemetry.facade import TelemetryFacade
from haso_house.telemetry.logging import EventLog, configure_logging
from haso_house.telemetry.metrics import PrometheusMetrics

type LogLine = MutableMapping[str, Any]


@dataclass(frozen=True, slots=True)
class Wired:
    """A facade and the three places its output lands."""

    telemetry: TelemetryFacade
    logger: FilteringBoundLogger
    lines: list[LogLine]
    exporter: InMemorySpanExporter
    metrics: PrometheusMetrics

    def spans(self) -> Sequence[ReadableSpan]:
        """The finished spans, in the order they ended."""
        return self.exporter.get_finished_spans()

    def lines_named(self, event: str) -> list[LogLine]:
        """The captured log lines with this event name."""
        return [line for line in self.lines if line["event"] == event]


class ScriptedExporter(SpanExporter):
    """Plays a collector's exporter: remembers how it was built, what it was given, and where."""

    def __init__(self, *, endpoint: str = "", timeout: float = 0.0) -> None:
        self.endpoint = endpoint
        self.timeout = timeout
        self.exported: list[str] = []
        self.export_threads: list[int] = []
        self.answer: SpanExportResult | Exception = SpanExportResult.SUCCESS
        self.closing_fails_with: Exception | None = None
        self.shut_down = False
        self.flushed_with: int | None = None

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.export_threads.append(threading.get_ident())
        if isinstance(self.answer, Exception):
            raise self.answer
        self.exported.extend(span.name for span in spans)
        return self.answer

    def shutdown(self) -> None:
        if self.closing_fails_with is not None:
            raise self.closing_fails_with
        self.shut_down = True

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        if self.closing_fails_with is not None:
            raise self.closing_fails_with
        self.flushed_with = timeout_millis
        return True


class HeardFailures:
    """An export-failure hook that remembers what it was told: (error class, repeated)."""

    def __init__(self) -> None:
        self.heard: list[tuple[str, bool]] = []

    def __call__(self, error_type: str, repeated: bool) -> None:
        self.heard.append((error_type, repeated))


class BrokenRegistry(PrometheusMetrics):
    """A metrics pipeline in which every write fails, the failure counter's included."""

    def count(self, metric: MetricName, amount: float, labels: Mapping[str, LabelValue]) -> None:
        raise MemoryError

    def observe(self, metric: MetricName, value: float, labels: Mapping[str, LabelValue]) -> None:
        raise MemoryError

    def gauge(self, metric: MetricName, value: float, labels: Mapping[str, LabelValue]) -> None:
        raise MemoryError


def standard_error_is_closed(logger: object, method_name: str, event_dict: LogLine) -> LogLine:
    """A structlog processor that breaks the log pipeline the way a closed stream does."""
    raise OSError("standard error is closed")


def logger_with(*processors: Processor) -> FilteringBoundLogger:
    """A structlog logger that runs `processors` and filters nothing."""
    logger = structlog.wrap_logger(
        structlog.PrintLogger(),
        processors=list(processors),
        wrapper_class=structlog.make_filtering_bound_logger(0),
        context_class=dict,
        cache_logger_on_first_use=False,
    )
    bound: FilteringBoundLogger = logger.bind()
    return bound


def wire(
    *,
    before_capture: Sequence[Processor] = (),
    span_processors: Sequence[SpanProcessor] = (),
    metrics: PrometheusMetrics | None = None,
) -> Wired:
    """Build a facade over in-memory sinks.

    `before_capture` processors run ahead of the capture (a raising one breaks the log pipeline);
    `span_processors` are added BEFORE the in-memory exporter's own processor.
    """
    capture = LogCapture()
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    for processor in span_processors:
        provider.add_span_processor(processor)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    registry = metrics if metrics is not None else PrometheusMetrics()
    logger = logger_with(*before_capture, capture)
    facade = TelemetryFacade(logger, provider.get_tracer("tests"), registry)
    return Wired(facade, logger, capture.entries, exporter, registry)


def scrape(metrics: PrometheusMetrics) -> list[Sample]:
    """Every sample of the scrape text."""
    text = metrics.render().decode()
    return [sample for family in text_string_to_metric_families(text) for sample in family.samples]


def value_of(metrics: PrometheusMetrics, name: str, **labels: str) -> float:
    """The value of the one series `name{labels}`; 0.0 when it has never been touched."""
    found = [s.value for s in scrape(metrics) if s.name == name and s.labels == labels]
    assert len(found) <= 1, f"{name}{labels} is ambiguous: {found}"
    return found[0] if found else 0.0


type Format = Literal["json", "console"]

FORBIDDEN = {  # every field name the redaction backstop must drop, with a value to look for
    "token": "elm-cottage-ha-credential",
    "authorization": "Bearer elm-cottage-client-credential",
    "key": "elm-cottage-client-credential-2",
    "secret": "elm-cottage-sealing-secret",
    "password": "elm-cottage-password",
    "request_state": "sealed-confirmation-state",
    "transcript": "unlock the front door please",
    "text": "the announcement somebody else wrote",
    "say": "the garage door is open",
}
LONG = "x" * 300


def json_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    """The JSON log lines written to standard error since the last call."""
    return [json.loads(line) for line in capsys.readouterr().err.splitlines()]


def configured(
    log_format: Format = "json", level: LogLevel = LogLevel.DEBUG, *, log_content: bool = False
) -> EventLog:
    """Configure real logging (JSON at debug unless told otherwise) and return its event log."""
    return EventLog(configure_logging(log_format=log_format, level=level, log_content=log_content))

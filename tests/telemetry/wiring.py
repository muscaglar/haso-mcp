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

from haso_house.ports import LabelValue, LogLevel, MetricName
from haso_house.telemetry import PrometheusMetrics, TelemetryFacade, configure_logging

type LogLine = MutableMapping[str, Any]

OTLP_MODULE = "opentelemetry.exporter.otlp.proto.http.trace_exporter"
COLLECTOR = "http://collector.example:4318"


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
    logger: FilteringBoundLogger = structlog.wrap_logger(
        structlog.PrintLogger(),
        processors=[*before_capture, capture],
        wrapper_class=structlog.make_filtering_bound_logger(0),
        context_class=dict,
        cache_logger_on_first_use=False,
    ).bind()
    facade = TelemetryFacade(logger, provider.get_tracer("tests"), registry)
    return Wired(facade, logger, capture.entries, exporter, registry)


def samples_of(page: str) -> list[Sample]:
    """Every sample of a `/metrics` page, read the way an operator's Prometheus reads it."""
    return [sample for family in text_string_to_metric_families(page) for sample in family.samples]


def scrape(metrics: PrometheusMetrics) -> list[Sample]:
    """Every sample of the scrape text."""
    return samples_of(metrics.render().decode())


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
    log_format: Format = "json", level: LogLevel = LogLevel.DEBUG
) -> FilteringBoundLogger:
    """Configure real logging (JSON at debug unless told otherwise) and return its logger."""
    return configure_logging(log_format=log_format, level=level)

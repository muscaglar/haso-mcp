"""Where a failed pipeline is written down: counted every time, logged without drowning the log."""

from __future__ import annotations

from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult

from haso_house.ports.telemetry_labels import Exporter
from haso_house.telemetry.facade import ExportFailures
from haso_house.telemetry.tracing import FailOpenSpanExporter
from tests.telemetry.wiring import (
    BrokenRegistry,
    ScriptedExporter,
    logger_with,
    standard_error_is_closed,
    value_of,
    wire,
)

FAILURES = "haso_telemetry_export_failures_total"
FAILED = "telemetry.export.failed"


def test_a_span_exporter_that_raises_is_logged_and_counted() -> None:
    wired = wire()
    collector = ScriptedExporter()
    collector.answer = ConnectionRefusedError("collector.example refused")
    failures = ExportFailures(wired.logger, wired.metrics)
    exporter = FailOpenSpanExporter(collector, failures.span_export_failed)
    processor = SimpleSpanProcessor(exporter)

    result = exporter.export([])
    processor.shutdown()

    assert result is SpanExportResult.FAILURE
    assert value_of(wired.metrics, FAILURES, exporter="traces") == 1.0
    assert wired.lines == [
        {
            "event": FAILED,
            "log_level": "warning",
            "exporter": "traces",
            "error_type": "ConnectionRefusedError",
        }
    ]


def test_a_collector_that_stays_down_is_counted_every_time_and_logged_once_per_outage() -> None:
    wired = wire()
    collector = ScriptedExporter()
    failures = ExportFailures(wired.logger, wired.metrics)
    exporter = FailOpenSpanExporter(collector, failures.span_export_failed)

    collector.answer = ConnectionRefusedError("collector.example refused")
    for _ in range(3):
        exporter.export([])
    collector.answer = SpanExportResult.SUCCESS
    exporter.export([])
    collector.answer = TimeoutError("collector.example timed out")
    exporter.export([])

    assert value_of(wired.metrics, FAILURES, exporter="traces") == 4.0
    assert [line["error_type"] for line in wired.lines_named(FAILED)] == [
        "ConnectionRefusedError",
        "TimeoutError",
    ], "a day without a collector must not be seventeen thousand identical warnings"


def test_recording_a_failure_never_raises_whatever_is_broken() -> None:
    failures = ExportFailures(logger_with(standard_error_is_closed), BrokenRegistry())

    failures.record(Exporter.LOGS, "OSError")

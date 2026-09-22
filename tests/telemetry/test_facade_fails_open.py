"""Telemetry must never break the work it observes. Remove the facade's guard and these go red.

A failed pipeline is also never silent: it is counted every time and logged without drowning
the log, by `ExportFailures`, for the facade and for the span exporter's thread alike.
"""

from __future__ import annotations

import contextvars
import json
from collections.abc import MutableMapping
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.export import SpanExportResult

from haso_house.domain import Mount
from haso_house.ports import LogEvent, MetricName, SpanName, StatusClass
from haso_house.telemetry import ExportFailures, TelemetryFacade
from haso_house.telemetry.tracing import FailOpenSpanExporter
from tests.telemetry.wiring import (
    BrokenRegistry,
    ScriptedExporter,
    standard_error_is_closed,
    value_of,
    wire,
)

FAILURES = "haso_telemetry_export_failures_total"
FAILED = "telemetry.export.failed"


def only_the_failure_report_gets_through(
    logger: object, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    if event_dict["event"] != FAILED:
        raise UnicodeEncodeError("ascii", "", 0, 1, "a processor bug")
    return event_dict


class BreaksOnStart(SpanProcessor):
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        raise RuntimeError("a span processor bug")


class BreaksOnEnd(SpanProcessor):
    def on_end(self, span: ReadableSpan) -> None:
        raise RuntimeError("a span processor bug")


class SpanThatBreaks(trace.NonRecordingSpan):
    """A span on which every write fails, as an SDK bug or a closed exporter would make it."""

    def set_attributes(self, attributes: object) -> None:
        raise RuntimeError("a span bug")

    def set_attribute(self, key: str, value: object) -> None:
        raise RuntimeError("a span bug")

    def set_status(self, status: object, description: str | None = None) -> None:
        raise RuntimeError("a span bug")


class TracerOfSpansThatBreak(trace.NoOpTracer):
    def start_span(self, *args: object, **kwargs: object) -> trace.Span:
        return SpanThatBreaks(trace.INVALID_SPAN_CONTEXT)


class WorkFailedError(Exception):
    """What the observed work itself raises; telemetry must not replace it."""


def test_a_log_pipeline_that_raises_costs_the_line_not_the_work() -> None:
    wired = wire(before_capture=[standard_error_is_closed])

    wired.telemetry.event(LogEvent.POLICY_DECISION, entity_count=2)

    assert wired.lines == []
    assert value_of(wired.metrics, FAILURES, exporter="logs") == 1.0


def test_an_error_is_still_counted_when_its_log_line_could_not_be_written() -> None:
    wired = wire(before_capture=[standard_error_is_closed])

    wired.telemetry.event(LogEvent.KEYS_LOAD_FAILED, error_type="ScannerError")

    assert value_of(wired.metrics, "haso_error_events_total", event="keys.load.failed") == 1.0


def test_a_failed_log_line_is_reported_with_the_error_class_and_the_bound_context() -> None:
    wired = wire(before_capture=[only_the_failure_report_gets_through])

    with wired.telemetry.bound(request_id="request-1"):
        wired.telemetry.event(LogEvent.POLICY_DECISION, entity_count=2)

    assert wired.lines == [
        {
            "event": FAILED,
            "log_level": "warning",
            "request_id": "request-1",
            "exporter": "logs",
            "error_type": "UnicodeEncodeError",
        }
    ]


def test_a_span_processor_that_raises_on_start_does_not_stop_the_work() -> None:
    wired = wire(span_processors=[BreaksOnStart()])
    done: list[str] = []

    with wired.telemetry.span(SpanName.EXECUTOR_EXECUTE, entity_count=2) as span:
        span.set(executed=2)
        done.append("executed")

    assert done == ["executed"]
    assert wired.spans() == ()
    assert value_of(wired.metrics, FAILURES, exporter="traces") == 1.0
    (line,) = wired.lines_named(FAILED)
    assert (line["exporter"], line["error_type"]) == ("traces", "RuntimeError")


def test_a_span_processor_that_raises_on_end_does_not_stop_the_work() -> None:
    wired = wire(span_processors=[BreaksOnEnd()])

    with wired.telemetry.span(SpanName.HOUSE_SYNC):
        pass

    assert value_of(wired.metrics, FAILURES, exporter="traces") == 1.0
    assert [line["error_type"] for line in wired.lines_named(FAILED)] == ["RuntimeError"]


def test_a_broken_tracer_never_replaces_the_error_of_the_work_itself() -> None:
    wired = wire(span_processors=[BreaksOnEnd()])
    raised = WorkFailedError()

    try:
        with wired.telemetry.span(SpanName.HA_REQUEST):
            raise raised
    except WorkFailedError as caught:
        assert caught is raised
    else:
        raise AssertionError("the work's own error was swallowed")

    assert value_of(wired.metrics, FAILURES, exporter="traces") == 1.0


def test_a_span_that_cannot_take_an_attribute_does_not_stop_the_work() -> None:
    wired = wire()
    telemetry = TelemetryFacade(wired.logger, TracerOfSpansThatBreak(), wired.metrics)
    done: list[str] = []

    with telemetry.span(SpanName.EXECUTOR_EXECUTE) as span:
        span.set(executed=2)
        done.append("executed")

    assert done == ["executed"]
    assert value_of(wired.metrics, FAILURES, exporter="traces") == 1.0
    assert [line["error_type"] for line in wired.lines_named(FAILED)] == ["RuntimeError"]


def test_a_span_that_cannot_be_marked_failed_never_replaces_the_error_of_the_work() -> None:
    wired = wire()
    telemetry = TelemetryFacade(wired.logger, TracerOfSpansThatBreak(), wired.metrics)
    raised = WorkFailedError()

    with pytest.raises(WorkFailedError) as caught, telemetry.span(SpanName.HA_REQUEST):
        raise raised

    assert caught.value is raised
    assert value_of(wired.metrics, FAILURES, exporter="traces") == 1.0


def test_a_bound_block_left_in_another_context_than_it_was_entered_in_raises_nothing() -> None:
    wired = wire()
    block = wired.telemetry.bound(request_id="request-1")

    contextvars.copy_context().run(block.__enter__)
    block.__exit__(None, None, None)
    wired.telemetry.event(LogEvent.SERVER_STOPPING)

    failed, stopping = wired.lines
    assert (failed["event"], failed["exporter"], failed["error_type"]) == (
        FAILED,
        "logs",
        "ValueError",
    )
    assert "request_id" not in stopping, "nothing was bound where the block was left"


def test_a_metric_used_against_the_catalogue_is_dropped_and_reported() -> None:
    wired = wire()
    telemetry = wired.telemetry

    an_entity_id: Any = "light.kitchen_ceiling"

    telemetry.count(MetricName.HTTP_REQUESTS, mount=Mount.VOICE)
    telemetry.observe(MetricName.HTTP_REQUESTS, 0.2, mount=Mount.VOICE, status_class=None)
    telemetry.gauge(MetricName.HOUSE_ENTITIES, 41.0, entity_id=an_entity_id)
    telemetry.count(MetricName.TOOL_DENIALS, mount=an_entity_id)
    telemetry.count(MetricName.IDEMPOTENT_REPLAYS, -1.0)
    telemetry.count(MetricName.TOOL_DENIALS, mount=Mount.VOICE)

    assert value_of(wired.metrics, FAILURES, exporter="metrics") == 5.0
    assert [line["error_type"] for line in wired.lines_named(FAILED)] == ["MetricUsageError"] * 5
    assert value_of(wired.metrics, "haso_http_requests_total", mount="voice") == 0.0
    assert value_of(wired.metrics, "haso_tool_denials_total", mount="voice") == 1.0
    assert "kitchen_ceiling" not in wired.metrics.render().decode()
    assert "kitchen_ceiling" not in json.dumps(wired.lines), "a refusal never quotes the value"


def test_a_metrics_pipeline_that_raises_is_still_logged() -> None:
    wired = wire(metrics=BrokenRegistry())
    telemetry = wired.telemetry

    telemetry.count(MetricName.HTTP_REQUESTS, mount=Mount.VOICE, status_class=StatusClass.SUCCESS)
    telemetry.observe(MetricName.RESOLVER_DURATION, 0.01)
    telemetry.gauge(MetricName.HA_LINK_UP, 1.0)

    assert [(line["exporter"], line["error_type"]) for line in wired.lines_named(FAILED)] == [
        ("metrics", "MemoryError")
    ] * 3


def test_with_every_pipeline_broken_the_work_still_runs() -> None:
    wired = wire(
        before_capture=[standard_error_is_closed],
        span_processors=[BreaksOnStart(), BreaksOnEnd()],
        metrics=BrokenRegistry(),
    )
    telemetry = wired.telemetry
    done: list[str] = []

    with telemetry.bound(request_id="request-1"), telemetry.span(SpanName.TOOL_CALL) as span:
        telemetry.event(LogEvent.TOOL_CALL_FINISHED)
        telemetry.count(MetricName.IDEMPOTENT_REPLAYS)
        span.set(status=None)
        done.append("answered")

    assert done == ["answered"]


def test_an_unknown_name_is_a_reported_failure_not_an_exception() -> None:
    wired = wire()
    not_an_event: Any = "made.up"
    not_a_span: Any = "made.up"
    not_a_metric: Any = "haso_made_up_total"

    wired.telemetry.event(not_an_event)
    with wired.telemetry.span(not_a_span):
        pass
    wired.telemetry.count(not_a_metric)

    # Nothing was raised. What an operator sees: each pipeline that was handed the unknown name
    # counted its failure, and a line names each of them.
    named = {line["exporter"] for line in wired.lines_named(FAILED)}
    assert named == {"logs", "metrics", "traces"}
    for exporter in named:
        assert value_of(wired.metrics, FAILURES, exporter=exporter) >= 1.0, exporter


def test_a_collector_that_stays_down_is_counted_every_time_and_logged_once_per_outage() -> None:
    wired = wire()
    collector = ScriptedExporter()
    failures = ExportFailures(wired.logger, wired.metrics)
    exporter = FailOpenSpanExporter(collector, failures.span_export_failed)

    collector.answer = ConnectionRefusedError("collector.example refused")
    results = [exporter.export([]) for _ in range(3)]
    collector.answer = SpanExportResult.SUCCESS
    exporter.export([])
    collector.answer = TimeoutError("collector.example timed out")
    exporter.export([])

    assert results == [SpanExportResult.FAILURE] * 3, "answered, never raised"
    assert value_of(wired.metrics, FAILURES, exporter="traces") == 4.0
    refused, timed_out = wired.lines
    assert refused == {
        "event": FAILED,
        "log_level": "warning",
        "exporter": "traces",
        "error_type": "ConnectionRefusedError",
    }, "a day without a collector must not be seventeen thousand identical warnings"
    assert timed_out["error_type"] == "TimeoutError"

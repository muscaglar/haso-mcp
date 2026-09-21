"""The production facade does what the port promises: levels, context, spans and metrics."""

from __future__ import annotations

import asyncio
import json

import pytest
from opentelemetry import trace
from opentelemetry.trace import StatusCode

from haso_house.domain.entry_points import EntryPoint, Mount
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.execution import CallStatus
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LOG_EVENTS, LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_labels import StatusClass
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.telemetry.facade import TelemetryFacade
from haso_house.telemetry.logging import configure_logging
from haso_house.telemetry.metrics import PrometheusMetrics
from haso_house.telemetry.tracing import build_tracer
from tests.telemetry.wiring import value_of, wire


class HouseUnreachableError(Exception):
    """Stands for whatever the observed work may raise."""


def test_the_facade_is_a_telemetry() -> None:
    telemetry: Telemetry = wire().telemetry

    telemetry.event(LogEvent.SERVER_STOPPING)
    with telemetry.span(SpanName.HOUSE_SYNC) as span:
        span.set(entities=41)


def test_the_real_pipeline_writes_each_event_at_its_catalogue_level_with_the_bound_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    telemetry = TelemetryFacade(
        configure_logging(log_format="json", level=LogLevel.DEBUG, log_content=False),
        build_tracer(service_name="haso-mcp", otlp_endpoint=None),
        PrometheusMetrics(),
    )

    with telemetry.bound(request_id="request-1", client_id="kitchen-node"):
        for event in LogEvent:
            telemetry.event(event)

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [(line["event"], line["level"]) for line in lines] == [
        (event.value, LOG_EVENTS[event].level.value) for event in LogEvent
    ]
    assert all(line["request_id"] == "request-1" for line in lines)
    assert all(line["client_id"] == "kitchen-node" for line in lines)


def test_field_values_are_exported_as_plain_text_numbers_and_flags() -> None:
    wired = wire()

    wired.telemetry.event(
        LogEvent.POLICY_DECISION,
        tier=Tier.WITNESS,
        reason=None,
        entity_count=7,
        confirmed=False,
    )
    wired.telemetry.event(
        LogEvent.EXECUTOR_CALL_FAILED, service=HouseService.LIGHT_TURN_ON, status=CallStatus.FAILED
    )
    wired.telemetry.event(LogEvent.SERVER_STARTED, mounts=("voice", "operator"), contract=1)

    decision, call, started = wired.lines
    assert decision == {
        "event": "policy.decision",
        "log_level": "info",
        "tier": "witness",
        "reason": None,
        "entity_count": 7,
        "confirmed": False,
    }
    assert call["service"] == "light_turn_on", "a non-string enum is its lower-cased member name"
    assert call["log_level"] == "warning"
    assert started["mounts"] == ["voice", "operator"]


def test_the_facade_does_not_police_the_catalogue() -> None:
    wired = wire()

    wired.telemetry.event(LogEvent.POLICY_DECISION, tier="not-a-tier", entity_count="many")
    wired.telemetry.event(LogEvent.SERVER_STOPPING, undeclared=1)

    assert [line["event"] for line in wired.lines] == ["policy.decision", "server.stopping"]
    assert wired.lines[0]["entity_count"] == "many"
    assert wired.lines[1]["undeclared"] == 1


def test_bound_context_is_on_every_line_inside_the_block_and_gone_after_it() -> None:
    wired = wire()
    telemetry = wired.telemetry

    telemetry.event(LogEvent.SERVER_STARTED)
    with telemetry.bound(request_id="request-1", client_id="kitchen-node"):
        telemetry.event(LogEvent.TOOL_CALL_DENIED, mount=Mount.VOICE)
        with telemetry.bound(decision_id="decision-1"):
            telemetry.event(LogEvent.POLICY_CLAMPED)
        telemetry.event(LogEvent.TOOL_CALL_FINISHED)
    telemetry.event(LogEvent.SERVER_STOPPING)

    before, denied, clamped, finished, after = wired.lines
    outer = {"request_id": "request-1", "client_id": "kitchen-node"}
    assert outer.items() <= denied.items()
    assert (outer | {"decision_id": "decision-1"}).items() <= clamped.items()
    assert outer.items() <= finished.items()
    assert "decision_id" not in finished, "leaving the inner block unbinds what it bound"
    for line in (before, after):
        assert not {"request_id", "client_id", "decision_id"} & set(line)


def test_bound_context_is_unbound_even_when_the_block_raises() -> None:
    wired = wire()

    with pytest.raises(HouseUnreachableError), wired.telemetry.bound(request_id="request-1"):
        raise HouseUnreachableError
    wired.telemetry.event(LogEvent.SERVER_STOPPING)

    assert "request_id" not in wired.lines[0]


async def test_bound_context_is_kept_apart_between_concurrent_tasks() -> None:
    wired = wire()
    telemetry = wired.telemetry
    kitchen_is_bound, study_has_logged = asyncio.Event(), asyncio.Event()

    async def kitchen() -> None:
        with telemetry.bound(client_id="kitchen-node"):
            kitchen_is_bound.set()
            await study_has_logged.wait()
            telemetry.event(LogEvent.TOOL_CALL_FINISHED)

    async def study() -> None:
        await kitchen_is_bound.wait()
        with telemetry.bound(client_id="study-node"):
            telemetry.event(LogEvent.TOOL_CALL_FINISHED)
        study_has_logged.set()

    async with asyncio.timeout(5):
        await asyncio.gather(kitchen(), study())
    telemetry.event(LogEvent.SERVER_STOPPING)

    assert [line.get("client_id") for line in wired.lines] == ["study-node", "kitchen-node", None]


async def test_a_task_inherits_the_context_bound_where_it_was_started() -> None:
    wired = wire()
    telemetry = wired.telemetry

    async def execute() -> None:
        telemetry.event(LogEvent.EXECUTOR_FINISHED)

    unbound = asyncio.create_task(execute())
    with telemetry.bound(decision_id="decision-1"):
        bound = asyncio.create_task(execute())
    async with asyncio.timeout(5):
        await asyncio.gather(unbound, bound)

    assert [line.get("decision_id") for line in wired.lines] == [None, "decision-1"]


def test_a_span_carries_its_attributes_and_the_bound_context_and_nests() -> None:
    wired = wire()
    telemetry = wired.telemetry

    with (
        telemetry.bound(request_id="request-1"),
        telemetry.span(SpanName.TOOL_CALL, status=None) as call,
    ):
        with telemetry.span(SpanName.EXECUTOR_CALL, service=HouseService.LIGHT_TURN_ON) as inner:
            inner.set(status=CallStatus.EXECUTED)
        call.set(status=EnvelopeStatus.OK, reason=None)

    executor_call, tool_call = wired.spans()
    assert tool_call.name == "tool.call"
    assert tool_call.attributes == {"request_id": "request-1", "status": "ok"}
    assert tool_call.parent is None
    assert executor_call.name == "executor.call"
    assert executor_call.attributes == {
        "request_id": "request-1",
        "service": "light_turn_on",
        "status": "executed",
    }
    assert executor_call.parent is not None
    assert tool_call.context is not None
    assert executor_call.parent.span_id == tool_call.context.span_id
    assert tool_call.status.status_code is StatusCode.UNSET
    assert trace.get_current_span() is trace.INVALID_SPAN, "the span is no longer current"


def test_an_exception_marks_the_span_failed_with_its_type_name_and_passes_unchanged() -> None:
    wired = wire()
    raised = HouseUnreachableError("lock.front_door did not answer")

    with pytest.raises(HouseUnreachableError) as caught, wired.telemetry.span(SpanName.HA_REQUEST):
        raise raised

    assert caught.value is raised
    (span,) = wired.spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description == "HouseUnreachableError"
    assert span.attributes == {"error.type": "HouseUnreachableError"}
    assert span.events == (), "no exception event: its message could quote anything"
    assert span.end_time is not None


async def test_cancellation_passes_through_a_span_without_marking_it_failed() -> None:
    wired = wire()
    inside = asyncio.Event()

    async def wait_for_a_witness() -> None:
        with wired.telemetry.span(SpanName.CHALLENGE_WAIT):
            inside.set()
            await asyncio.Event().wait()

    waiting = asyncio.create_task(wait_for_a_witness())
    async with asyncio.timeout(5):
        await inside.wait()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    (span,) = wired.spans()
    assert span.status.status_code is StatusCode.UNSET
    assert span.attributes == {}
    assert span.end_time is not None, "the span is still closed"


def test_metrics_reach_the_registry_with_their_labels() -> None:
    wired = wire()
    telemetry = wired.telemetry

    telemetry.count(MetricName.HTTP_REQUESTS, mount=Mount.VOICE, status_class=StatusClass.SUCCESS)
    telemetry.count(MetricName.OUTBOX_ITEMS, 3.0, event=None)
    telemetry.observe(MetricName.TOOL_CALL_DURATION, 0.2, tool=EntryPoint.ACT)
    telemetry.gauge(MetricName.HA_LINK_UP, 1.0)

    metrics = wired.metrics
    assert value_of(metrics, "haso_http_requests_total", mount="voice", status_class="2xx") == 1.0
    assert value_of(metrics, "haso_outbox_items_total", event="none") == 3.0
    assert value_of(metrics, "haso_tool_call_duration_seconds_sum", tool="act") == 0.2
    assert value_of(metrics, "haso_ha_link_up") == 1.0
    assert wired.lines == [], "nothing failed, so nothing was logged"

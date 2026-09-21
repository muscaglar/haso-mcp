"""The recording telemetry is strict: a slip against the catalogue fails the test that made it."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import (
    CallStatus,
    ClientKind,
    EntryPoint,
    EnvelopeStatus,
    HouseService,
    RateBucket,
    Tier,
)
from haso_house.ports import (
    ErrorEvent,
    LogEvent,
    LogLevel,
    MetricName,
    SpanName,
    Telemetry,
    TelemetryContractError,
)
from haso_house.testing import FakeClock, RecordingTelemetry


def test_the_recording_telemetry_is_a_telemetry() -> None:
    telemetry: Telemetry = RecordingTelemetry()

    telemetry.event(LogEvent.SERVER_STOPPING)


def test_an_event_is_recorded_with_its_catalogue_level_and_the_bound_context() -> None:
    telemetry = RecordingTelemetry()

    with telemetry.bound(request_id="request-1", client_id="kitchen-node"):
        with telemetry.bound(decision_id="decision-1"):
            telemetry.event(LogEvent.POLICY_DECISION, tier=Tier.WITNESS, entity_count=2)
        telemetry.event(LogEvent.RATELIMIT_LIMITED, bucket=RateBucket.HOUSE_ACT)
    telemetry.event(LogEvent.SERVER_STOPPING)

    decision, limited, stopping = telemetry.events
    assert decision.level is LogLevel.INFO
    assert decision.fields == {"tier": Tier.WITNESS, "entity_count": 2}
    assert decision.context == {
        "request_id": "request-1",
        "client_id": "kitchen-node",
        "decision_id": "decision-1",
    }
    assert "decision_id" not in limited.context, "leaving the block unbinds what it bound"
    assert limited.level is LogLevel.WARNING
    assert stopping.context == {}


def test_an_undeclared_log_field_is_a_contract_error() -> None:
    with pytest.raises(TelemetryContractError, match="entity_id"):
        RecordingTelemetry().event(LogEvent.POLICY_DECISION, entity_id="light.kitchen_ceiling")


def test_a_field_cannot_be_handed_an_entity_id_a_sentence_or_the_wrong_enum() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(TelemetryContractError, match="service"):
        telemetry.event(LogEvent.HA_VOICE_BLOCKED, rule_id="builtin.lock", service="lock.unlock")
    with pytest.raises(TelemetryContractError, match="reason"):
        telemetry.event(LogEvent.CHALLENGE_REFUSED, reason="the person walked away")
    with pytest.raises(TelemetryContractError, match="error_type"):
        telemetry.event(LogEvent.HOUSE_SYNC_FAILED, error_type="could not reach the house today")
    with (
        pytest.raises(TelemetryContractError, match="status"),
        telemetry.span(SpanName.EXECUTOR_CALL, status=Tier.WITNESS),
    ):
        pass
    assert telemetry.events == []


def test_a_span_attribute_set_later_is_type_checked_too() -> None:
    telemetry = RecordingTelemetry()

    with telemetry.span(SpanName.EXECUTOR_CALL) as span:
        span.set(service=HouseService.LIGHT_TURN_ON, status=CallStatus.EXECUTED)
        with pytest.raises(TelemetryContractError, match="service"):
            span.set(service="light.turn_on")


def test_an_unknown_context_key_is_a_contract_error() -> None:
    with (
        pytest.raises(TelemetryContractError, match="transcript"),
        RecordingTelemetry().bound(transcript="open the garage"),
    ):
        pass


async def test_context_is_kept_apart_between_concurrent_tasks() -> None:
    telemetry = RecordingTelemetry()
    clock = FakeClock()

    async def request(name: str) -> None:
        with telemetry.bound(request_id=name):
            await clock.sleep(0)
            telemetry.event(LogEvent.SERVER_STOPPING)

    await asyncio.gather(request("request-a"), request("request-b"))

    assert sorted(event.context["request_id"] for event in telemetry.events) == [
        "request-a",
        "request-b",
    ]


def test_spans_nest_and_collect_attributes() -> None:
    telemetry = RecordingTelemetry()

    with telemetry.span(SpanName.TOOL_CALL) as outer:
        with telemetry.span(SpanName.POLICY_EVALUATE, entity_count=2) as inner:
            inner.set(tier=Tier.KEY_ALONE)
        outer.set(status=EnvelopeStatus.OK)

    tool_call, evaluate = telemetry.spans
    assert evaluate.parent is tool_call
    assert tool_call.parent is None
    assert evaluate.attributes == {"entity_count": 2, "tier": Tier.KEY_ALONE}
    assert tool_call.finished
    assert evaluate.error_type is None
    assert telemetry.spans_named(SpanName.POLICY_EVALUATE) == [evaluate]


def test_an_exception_marks_the_span_failed_and_is_not_swallowed() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(LookupError), telemetry.span(SpanName.HA_REQUEST):
        raise LookupError("gone")

    span = telemetry.spans[0]
    assert span.error_type == "LookupError"
    assert span.finished


def test_an_undeclared_span_attribute_is_a_contract_error() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(TelemetryContractError):
        telemetry.span(SpanName.HA_REQUEST, entity_id="light.kitchen_ceiling").__enter__()
    with telemetry.span(SpanName.HA_REQUEST) as span, pytest.raises(TelemetryContractError):
        span.set(transcript="open the garage")


def test_counters_add_up_and_can_be_filtered_by_label() -> None:
    telemetry = RecordingTelemetry()
    voice = ClientKind.VOICE

    telemetry.count(
        MetricName.TOOL_CALLS, tool=EntryPoint.ACT, status=EnvelopeStatus.OK, client_kind=voice
    )
    telemetry.count(
        MetricName.TOOL_CALLS,
        2,
        tool=EntryPoint.ACT,
        status=EnvelopeStatus.REFUSED,
        client_kind=voice,
    )
    telemetry.count(
        MetricName.TOOL_CALLS, tool=EntryPoint.FIND, status=EnvelopeStatus.OK, client_kind=voice
    )

    assert telemetry.total(MetricName.TOOL_CALLS) == 4
    assert telemetry.total(MetricName.TOOL_CALLS, tool=EntryPoint.ACT) == 3
    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.REFUSED) == 2
    assert telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0


def test_labels_are_rendered_as_they_will_be_exported() -> None:
    telemetry = RecordingTelemetry()

    telemetry.count(
        MetricName.EXECUTOR_CALLS, service=HouseService.LIGHT_TURN_ON, status=CallStatus.EXECUTED
    )
    telemetry.count(MetricName.NODE_HELLOS, client_id="kitchen-node", compatible=True)

    assert telemetry.metrics[0].labels == {"service": "light_turn_on", "status": "executed"}
    assert telemetry.metrics[1].labels == {"client_id": "kitchen-node", "compatible": "true"}


def test_histograms_and_gauges_are_recorded_and_the_last_gauge_value_is_found() -> None:
    telemetry = RecordingTelemetry()

    telemetry.observe(MetricName.TOOL_CALL_DURATION, 0.25, tool=EntryPoint.ACT)
    telemetry.gauge(MetricName.HA_LINK_UP, 1)
    telemetry.gauge(MetricName.HA_LINK_UP, 0)

    assert telemetry.last(MetricName.HA_LINK_UP) == 0
    assert telemetry.last(MetricName.TOOL_CALL_DURATION, tool=EntryPoint.ACT) == 0.25
    assert telemetry.last(MetricName.HOUSE_ENTITIES) is None


def test_an_entity_id_can_never_become_a_metric_label() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(TelemetryContractError, match="labels"):
        telemetry.count(MetricName.IDEMPOTENT_REPLAYS, entity_id="light.kitchen_ceiling")
    with pytest.raises(TelemetryContractError, match="must be EntryPoint"):
        telemetry.observe(MetricName.TOOL_CALL_DURATION, 0.1, tool="light.kitchen_ceiling")


def test_a_missing_label_and_a_wrong_instrument_are_contract_errors() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(TelemetryContractError, match="labels"):
        telemetry.count(MetricName.TOOL_CALLS, tool=EntryPoint.ACT)
    with pytest.raises(TelemetryContractError, match="is a gauge"):
        telemetry.count(MetricName.HA_LINK_UP)


def test_warnings_and_errors_are_easy_to_assert_on() -> None:
    telemetry = RecordingTelemetry()
    telemetry.event(LogEvent.SERVER_STOPPING)
    telemetry.event(LogEvent.RATELIMIT_LIMITED)
    telemetry.event(LogEvent.EXECUTOR_FORGED_APPROVAL)

    assert [e.event for e in telemetry.at_or_above(LogLevel.WARNING)] == [
        LogEvent.RATELIMIT_LIMITED,
        LogEvent.EXECUTOR_FORGED_APPROVAL,
    ]
    assert telemetry.events_named(LogEvent.EXECUTOR_FORGED_APPROVAL)[0].level is LogLevel.ERROR


def test_an_error_level_event_is_counted_as_the_production_facade_counts_it() -> None:
    telemetry = RecordingTelemetry()

    telemetry.event(LogEvent.RATELIMIT_LIMITED)
    telemetry.event(LogEvent.TOOL_CALL_CRASHED, error_type="KeyError")

    assert telemetry.total(MetricName.ERROR_EVENTS) == 1.0
    assert telemetry.total(MetricName.ERROR_EVENTS, event=ErrorEvent.TOOL_CALL_CRASHED) == 1.0

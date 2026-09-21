"""What the executor logs, traces and counts, against the strict recording telemetry."""

from __future__ import annotations

from haso_house.domain.execution import CallStatus
from haso_house.domain.ha_requests import CallService
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import approved_action
from haso_house.testing.elm_cottage import Elm
from tests.executor.rig import ATTIC, KITCHEN_LIGHTS, bench, lights_on, report_of

CEILING, COUNTER, _ = KITCHEN_LIGHTS
LIGHT_ON = HouseService.LIGHT_TURN_ON


async def test_a_finished_run_is_logged_with_counts_and_services_never_with_entities() -> None:
    rig = bench()
    calls = (
        *lights_on(CEILING, ATTIC),
        ServiceCall(HouseService.MEDIA_PAUSE, (Elm.kitchen_speaker,)),
    )

    await rig.executor.execute(approved_action(rig.minter, calls))

    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.level is LogLevel.INFO
    assert finished.fields == {
        "executed": 2,
        "failed": 1,
        "duration_ms": 0.0,
        "replayed": False,
        "services": ("light.turn_on", "media_player.media_pause"),
    }


async def test_every_call_is_a_span_under_the_run_and_a_counter_by_service_and_status() -> None:
    rig = bench()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC, COUNTER)))

    (run,) = rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    assert run.attributes == {"entity_count": 3, "executed": 2, "failed": 1, "replayed": False}
    assert run.finished
    calls = rig.telemetry.spans_named(SpanName.EXECUTOR_CALL)
    assert [span.attributes for span in calls] == [
        {"service": LIGHT_ON, "status": CallStatus.EXECUTED},
        {"service": LIGHT_ON, "status": CallStatus.FAILED},
        {"service": LIGHT_ON, "status": CallStatus.EXECUTED},
    ]
    assert all(span.parent is run and span.finished for span in calls)
    counted = rig.telemetry.total
    assert counted(MetricName.EXECUTOR_CALLS, service=LIGHT_ON, status=CallStatus.EXECUTED) == 2
    assert counted(MetricName.EXECUTOR_CALLS, service=LIGHT_ON, status=CallStatus.FAILED) == 1
    assert counted(MetricName.EXECUTOR_CALLS) == 3


async def test_a_call_that_did_not_succeed_is_a_warning_with_its_code() -> None:
    rig = bench()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC)))

    (failed,) = rig.telemetry.events_named(LogEvent.EXECUTOR_CALL_FAILED)
    assert failed.level is LogLevel.WARNING
    assert failed.fields == {
        "service": LIGHT_ON,
        "status": CallStatus.FAILED,
        "error_code": "not_found",
    }


async def test_a_clean_run_logs_nothing_above_info() -> None:
    rig = bench()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING)))

    assert rig.telemetry.at_or_above(LogLevel.WARNING) == []


async def test_the_duration_of_a_run_is_observed_in_seconds() -> None:
    rig = bench()
    rig.link.hold(CallService)
    running = await rig.running(approved_action(rig.minter, lights_on(CEILING)))

    await rig.clock.advance(5)

    assert report_of(running).failed_ids == (CEILING,)
    assert rig.telemetry.last(MetricName.EXECUTOR_DURATION) == 5.0
    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.fields["duration_ms"] == 5000.0


async def test_a_replay_is_logged_traced_and_counted_as_one() -> None:
    rig = bench()
    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC)))

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC)))

    first, replay = rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    assert first.attributes["replayed"] is False
    assert replay.attributes == {"entity_count": 2, "executed": 1, "failed": 1, "replayed": True}
    assert [
        e.fields["replayed"] for e in rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    ] == [
        False,
        True,
    ]
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 1
    assert len(rig.telemetry.spans_named(SpanName.EXECUTOR_CALL)) == 2
    assert len([m for m in rig.telemetry.metrics if m.metric is MetricName.EXECUTOR_DURATION]) == 1


async def test_the_shielded_run_keeps_the_identifiers_its_caller_had_bound() -> None:
    rig = bench()
    rig.link.hold(CallService)
    with rig.telemetry.bound(request_id="request-1", decision_id="decision-1"):
        caller = await rig.running(approved_action(rig.minter, lights_on(CEILING)))
    caller.cancel()
    await rig.clock.settle()

    rig.link.release(CallService)
    await rig.executor.aclose()

    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.context == {"request_id": "request-1", "decision_id": "decision-1"}
    (call,) = rig.telemetry.spans_named(SpanName.EXECUTOR_CALL)
    assert call.context == finished.context

"""The run belongs to the executor: a caller that hangs up stops nothing, and aclose drains it."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import AuditKind, CallService, CallStatus, ExecutionReport
from haso_house.ports import HouseUnavailableError, LogEvent, MetricName
from haso_house.testing import Elm, FakeClock, approved_action
from tests.executor.rig import (
    TWELVE_LIGHTS,
    StubCaller,
    build_rig,
    lights_on,
    other_tasks,
    report_of,
)

SIX_LIGHTS = TWELVE_LIGHTS[:6]


async def test_cancelling_the_caller_does_not_stop_the_run() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    caller = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))
    called_before_the_hang_up = len(rig.link.asked)

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    rig.link.release(CallService)
    await rig.executor.aclose()

    assert called_before_the_hang_up == 4
    assert [call.entity_ids for call in rig.link.service_calls] == [
        (light,) for light in SIX_LIGHTS
    ]
    assert all(rig.state_of(light) == "on" for light in SIX_LIGHTS)


async def test_the_execution_record_is_written_although_nobody_waits_for_the_report() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    caller = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))
    caller.cancel()
    await rig.clock.settle()

    rig.link.release(CallService)
    await rig.executor.aclose()

    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert record.entity_ids == SIX_LIGHTS
    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.fields["executed"] == 6


async def test_a_retry_after_the_hang_up_gets_the_report_of_the_run_it_abandoned() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    caller = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))
    caller.cancel()
    await rig.clock.settle()
    rig.link.release(CallService)

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.replayed
    assert report.executed_ids == (Elm.kitchen_ceiling,)
    assert len(rig.link.service_calls) == 1


async def test_a_second_caller_that_joined_the_run_cannot_stop_it_either() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    first = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))
    joined = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))

    joined.cancel()
    await rig.clock.settle()
    rig.link.release(CallService)
    await rig.executor.aclose()
    await rig.clock.settle()

    assert joined.cancelled()
    assert report_of(first).executed_ids == SIX_LIGHTS
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1


async def test_aclose_returns_only_when_the_run_is_done_and_leaves_no_task_behind() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    caller = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))
    caller.cancel()
    closing = asyncio.ensure_future(rig.executor.aclose())

    await rig.clock.advance(9.9)
    closed_too_early = closing.done()
    await rig.clock.advance(0.1)

    assert not closed_too_early
    assert closing.done()
    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert record.failed_ids == SIX_LIGHTS
    assert other_tasks() == set()
    assert rig.clock.sleepers == 0


async def test_aclose_with_nothing_in_flight_returns_at_once_and_may_be_called_again() -> None:
    rig = build_rig()
    await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    closings = [asyncio.ensure_future(rig.executor.aclose())]
    await rig.clock.settle()
    closings.append(asyncio.ensure_future(rig.executor.aclose()))
    await rig.clock.settle()

    assert [(closing.done(), closing.exception()) for closing in closings] == [(True, None)] * 2
    assert other_tasks() == set()
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1


async def test_aclose_waits_for_every_run_in_flight() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, seconds={Elm.kitchen_ceiling: 1.0, Elm.lounge_lamp: 3.0})
    rig = build_rig(caller, clock=clock)
    await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))
    await rig.running(
        approved_action(rig.minter, lights_on(Elm.lounge_lamp), idempotency_key="turn-2-call-1")
    )
    closing = asyncio.ensure_future(rig.executor.aclose())

    await clock.advance(1)
    closed_after_the_first = closing.done()
    await clock.advance(2)

    assert not closed_after_the_first
    assert closing.done()
    assert caller.finished == [Elm.kitchen_ceiling, Elm.lounge_lamp]
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 2


async def test_cancelling_aclose_cancels_the_runs_and_their_calls_and_awaits_them() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=3600.0)
    rig = build_rig(caller, clock=clock)
    running = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))
    closing = asyncio.ensure_future(rig.executor.aclose())
    await clock.settle()

    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    await clock.settle()
    assert sorted(caller.cancelled) == sorted(SIX_LIGHTS[:4])
    assert caller.started == list(SIX_LIGHTS[:4])
    assert running.cancelled()
    assert other_tasks() == set()
    assert clock.sleepers == 0
    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert (record.entity_ids, record.failed_ids) == ((), SIX_LIGHTS)


async def test_a_run_cancelled_half_way_still_records_what_it_had_changed() -> None:
    clock = FakeClock()
    done_in_a_second = dict.fromkeys(SIX_LIGHTS[:2], 1.0)
    caller = StubCaller(clock, seconds=done_in_a_second, every_call_takes=3600.0)
    rig = build_rig(caller, clock=clock)
    running = await rig.running(approved_action(rig.minter, lights_on(*SIX_LIGHTS)))
    await clock.advance(1)
    closing = asyncio.ensure_future(rig.executor.aclose())
    await clock.settle()

    closing.cancel()
    await clock.settle()

    assert closing.cancelled()
    assert running.cancelled()
    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert record.entity_ids == SIX_LIGHTS[:2]
    assert record.failed_ids == SIX_LIGHTS[2:]
    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert (finished.fields["executed"], finished.fields["failed"]) == (2, 4)
    assert rig.telemetry.last(MetricName.EXECUTOR_DURATION) == 1.0
    # The calls that were cut off are nobody's failure: they are not counted or logged as one.
    assert rig.telemetry.total(MetricName.EXECUTOR_CALLS) == 2
    assert rig.telemetry.events_named(LogEvent.EXECUTOR_CALL_FAILED) == []
    assert other_tasks() == set()
    assert clock.sleepers == 0


async def test_after_aclose_nothing_new_is_started() -> None:
    rig = build_rig()
    await rig.executor.aclose()

    with pytest.raises(HouseUnavailableError):
        await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert rig.link.asked == []
    assert rig.state_of(Elm.kitchen_ceiling) == "off"
    assert rig.audit.records == []
    assert other_tasks() == set()


async def test_a_request_that_arrives_during_the_drain_is_refused_and_the_drain_ends() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    first = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))
    closing = asyncio.ensure_future(rig.executor.aclose())
    await rig.clock.settle()

    late = approved_action(rig.minter, lights_on(Elm.lounge_lamp), idempotency_key="turn-2-call-1")
    refused = await rig.running(late)
    closed_while_the_first_run_was_going = closing.done()
    rig.link.release(CallService)
    await rig.clock.settle()

    with pytest.raises(HouseUnavailableError):
        report_of(refused)
    assert not closed_while_the_first_run_was_going
    assert closing.done()
    assert report_of(first).executed_ids == (Elm.kitchen_ceiling,)
    assert rig.state_of(Elm.lounge_lamp) == "off"
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1
    assert other_tasks() == set()


async def test_a_retry_during_the_drain_is_refused_too_and_the_first_run_is_not_disturbed() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    first = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))
    closing = asyncio.ensure_future(rig.executor.aclose())
    await rig.clock.settle()

    retry = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))
    refused_at_once = retry.done()
    rig.link.release(CallService)
    await rig.clock.settle()

    assert refused_at_once
    with pytest.raises(HouseUnavailableError):
        report_of(retry)
    assert closing.done()
    assert report_of(first).executed_ids == (Elm.kitchen_ceiling,)
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0


async def test_a_timed_out_run_the_caller_waited_for_leaves_nothing_behind() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    running = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    await rig.clock.advance(5)

    assert report_of(running).outcomes[0].status is CallStatus.TIMED_OUT
    assert other_tasks() == set()
    assert rig.clock.sleepers == 0


# ------------------------------------------- what an abandoned run came to is told when it ends


async def test_the_end_of_an_abandoned_run_is_told_once_with_its_report() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    action = approved_action(rig.minter, lights_on(Elm.kitchen_ceiling))
    caller = await rig.running(action)
    caller.cancel()
    told: list[ExecutionReport | None] = []

    rig.executor.when_ended(action, told.append)
    await rig.clock.settle()
    assert told == []
    rig.link.release(CallService)
    await rig.executor.aclose()
    await rig.clock.settle()

    (report,) = told
    assert report is not None
    assert (report.executed_ids, report.replayed) == ((Elm.kitchen_ceiling,), False)


async def test_a_run_that_never_was_or_that_a_shutdown_cut_short_has_no_report_to_tell() -> None:
    rig = build_rig()
    told: list[ExecutionReport | None] = []
    action = approved_action(rig.minter, lights_on(Elm.kitchen_ceiling))
    rig.executor.when_ended(action, told.append)
    assert told == [None]

    rig.link.hold(CallService)
    caller = await rig.running(action)
    rig.executor.when_ended(action, told.append)
    closing = asyncio.ensure_future(rig.executor.aclose())
    await rig.clock.settle()
    closing.cancel()  # a second Ctrl-C
    await asyncio.gather(closing, caller, return_exceptions=True)
    await rig.clock.settle()

    assert told == [None, None]

"""One call per entity, four at a time, in dispatch order, and no entity can stop the others."""

from __future__ import annotations

import asyncio

from haso_house.domain.audit import AuditKind
from haso_house.domain.execution import CallStatus, EntityOutcome
from haso_house.domain.ha_requests import CallService
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.ha_link import HaRequestFailedError
from haso_house.ports.ha_roles import NeverTierError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import approved_action
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import FakeClock
from tests.executor.rig import (
    ATTIC,
    KITCHEN_LIGHTS,
    TWELVE_LIGHTS,
    StubCaller,
    bench,
    lights_on,
    report_of,
    witnessed,
)

CEILING, COUNTER, TABLE = KITCHEN_LIGHTS


async def test_every_entity_gets_a_call_of_its_own() -> None:
    rig = bench()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, COUNTER, TABLE)))

    assert [call.entity_ids for call in rig.link.service_calls] == [
        (CEILING,),
        (COUNTER,),
        (TABLE,),
    ]


async def test_the_data_policy_approved_travels_with_every_single_call() -> None:
    rig = bench()
    dimmed = ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, COUNTER), {"brightness_pct": 40})

    await rig.executor.execute(approved_action(rig.minter, (dimmed,)))

    assert [dict(call.data) for call in rig.link.service_calls] == [{"brightness_pct": 40}] * 2


async def test_one_failing_entity_never_stops_the_others() -> None:
    rig = bench()

    report = await rig.executor.execute(
        approved_action(rig.minter, lights_on(CEILING, ATTIC, TABLE))
    )

    assert [outcome.status for outcome in report.outcomes] == [
        CallStatus.EXECUTED,
        CallStatus.FAILED,
        CallStatus.EXECUTED,
    ]
    assert report.executed_ids == (CEILING, TABLE)
    assert report.failed_ids == (ATTIC,)
    assert (rig.state_of(CEILING), rig.state_of(TABLE)) == ("on", "on")


async def test_a_blocked_entity_and_a_crashing_one_do_not_stop_the_others_either() -> None:
    clock = FakeClock()
    errors = {CEILING: NeverTierError(CEILING, "elm.door_release"), COUNTER: RuntimeError("bug")}
    caller = StubCaller(clock, errors=errors)
    rig = bench(caller, clock=clock)

    report = await rig.executor.execute(
        approved_action(rig.minter, lights_on(CEILING, COUNTER, TABLE))
    )

    assert [outcome.status for outcome in report.outcomes] == [
        CallStatus.BLOCKED,
        CallStatus.FAILED,
        CallStatus.EXECUTED,
    ]
    assert caller.finished == [TABLE]


async def test_a_caller_that_leaks_a_cancellation_for_one_entity_does_not_stop_the_run() -> None:
    """Nobody cancelled anything: the misbehaving call is one entity's failure, like any other."""
    clock = FakeClock()
    caller = StubCaller(clock, errors={COUNTER: asyncio.CancelledError()})
    rig = bench(caller, clock=clock)

    running = await rig.running(approved_action(rig.minter, lights_on(CEILING, COUNTER, TABLE)))

    assert report_of(running).outcomes == (
        EntityOutcome(CEILING, HouseService.LIGHT_TURN_ON, CallStatus.EXECUTED),
        EntityOutcome(COUNTER, HouseService.LIGHT_TURN_ON, CallStatus.FAILED, "cancelled"),
        EntityOutcome(TABLE, HouseService.LIGHT_TURN_ON, CallStatus.EXECUTED),
    )
    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert (record.entity_ids, record.failed_ids) == ((CEILING, TABLE), (COUNTER,))
    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert (finished.fields["executed"], finished.fields["failed"]) == (2, 1)
    again = await rig.executor.execute(
        approved_action(rig.minter, lights_on(CEILING, COUNTER, TABLE))
    )
    assert again.replayed
    assert caller.finished == [CEILING, TABLE]


async def test_outcomes_are_in_dispatch_order_however_the_calls_finish() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, seconds={CEILING: 3.0, COUNTER: 1.0, TABLE: 2.0})
    rig = bench(caller, clock=clock)
    calls = (
        ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, COUNTER)),
        ServiceCall(HouseService.LIGHT_TURN_OFF, (TABLE,)),
    )
    running = await rig.running(approved_action(rig.minter, calls))

    await clock.advance(3)

    assert caller.finished == [COUNTER, TABLE, CEILING]
    assert [(o.entity_id, o.service) for o in report_of(running).outcomes] == [
        (CEILING, HouseService.LIGHT_TURN_ON),
        (COUNTER, HouseService.LIGHT_TURN_ON),
        (TABLE, HouseService.LIGHT_TURN_OFF),
    ]


async def test_twelve_held_entities_finish_in_fifteen_seconds_not_sixty() -> None:
    rig = bench()
    rig.link.hold(CallService)
    running = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))

    await rig.clock.advance(14.9)
    asked_before_the_last_limit = len(rig.link.asked)
    still_running = not running.done()
    await rig.clock.advance(0.1)

    assert still_running
    assert asked_before_the_last_limit == 12
    report = report_of(running)
    assert [outcome.entity_id for outcome in report.outcomes] == list(TWELVE_LIGHTS)
    assert {outcome.status for outcome in report.outcomes} == {CallStatus.TIMED_OUT}
    assert (report.finished_at - report.started_at).total_seconds() == 15.0


async def test_at_most_four_calls_are_in_flight_at_once_and_they_start_in_order() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=1.0)
    rig = bench(caller, clock=clock)
    running = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))

    started_at_once = list(caller.started)
    await clock.advance(3)

    assert started_at_once == list(TWELVE_LIGHTS[:4])
    assert caller.started == list(TWELVE_LIGHTS)
    assert caller.peak == 4
    assert report_of(running).is_complete


async def test_the_concurrency_bound_is_the_one_the_executor_was_given() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=1.0)
    rig = bench(caller, clock=clock, max_concurrent=2)
    running = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))

    started_at_once = list(caller.started)
    await clock.advance(6)

    assert started_at_once == list(TWELVE_LIGHTS[:2])
    assert caller.peak == 2
    assert report_of(running).is_complete


async def test_the_call_limit_is_the_one_the_executor_was_given() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=3600.0)
    rig = bench(caller, clock=clock, call_timeout_s=2.0)
    running = await rig.running(approved_action(rig.minter, lights_on(CEILING)))

    await clock.advance(1.9)
    still_waiting = not running.done()
    await clock.advance(0.1)

    assert still_waiting
    assert [outcome.status for outcome in report_of(running).outcomes] == [CallStatus.TIMED_OUT]


async def test_a_slow_entity_holds_one_place_not_the_queue() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, seconds={TWELVE_LIGHTS[0]: 3600.0})
    rig = bench(caller, clock=clock)

    running = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))

    await clock.advance(1)
    finished_while_the_slow_one_hangs = list(caller.finished)
    await clock.advance(4)

    assert finished_while_the_slow_one_hangs == list(TWELVE_LIGHTS[1:])
    assert report_of(running).failed_ids == (TWELVE_LIGHTS[0],)


async def test_a_failure_in_the_first_batch_does_not_stop_the_later_batches() -> None:
    rig = bench()
    rig.link.fail_next(CallService, HaRequestFailedError("unknown_error"), times=4)

    report = await rig.executor.execute(witnessed(rig.minter, *TWELVE_LIGHTS))

    assert report.failed_ids == TWELVE_LIGHTS[:4]
    assert report.executed_ids == TWELVE_LIGHTS[4:]
    assert rig.state_of(Elm.lounge_lamp) == "on"

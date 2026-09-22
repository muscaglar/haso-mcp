"""One call per entity: the outcome each failure becomes, isolation, order and the bound of four."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from haso_house.domain import (
    AuditedTargets,
    AuditKind,
    CallService,
    CallStatus,
    EntityOutcome,
    HaRequestKind,
    HouseService,
    InvalidValueError,
    NeverRules,
    ServiceCall,
)
from haso_house.executor import Executor
from haso_house.ha import VoiceHa
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseNotSyncedError,
    HouseUnavailableError,
    LogEvent,
    MetricName,
    NeverTierError,
    RequestResult,
    SpanName,
    UnauditedTargetError,
)
from haso_house.testing import (
    Elm,
    FakeClock,
    InMemoryAuditSink,
    StaticHouseView,
    approval_authority,
    approved_action,
    elm_policy,
    elm_snapshot,
)
from tests.executor.rig import (
    ATTIC,
    KITCHEN_LIGHTS,
    TWELVE_LIGHTS,
    AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError,
    StubCaller,
    build_rig,
    lights_on,
    report_of,
    witnessed,
)
from tests.ha_link.harness import Harness

# ------------------------------------------------------------------------------------------------
# What a service call can raise, and the outcome each becomes. None of it raises from execute().
# ------------------------------------------------------------------------------------------------

LIGHT_ON = HouseService.LIGHT_TURN_ON
CEILING, COUNTER, TABLE = KITCHEN_LIGHTS


def _outcome(status: CallStatus, error_code: str | None) -> EntityOutcome:
    return EntityOutcome(Elm.kitchen_ceiling, LIGHT_ON, status, error_code)


async def test_an_accepted_call_is_executed() -> None:
    rig = build_rig()

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(CallStatus.EXECUTED, None),)
    assert rig.state_of(Elm.kitchen_ceiling) == "on"
    assert report.is_complete


@pytest.mark.parametrize(
    ("limit_s", "held_at_the_link"),
    [(5.0, False), (5.0, True), (2.0, False)],
    ids=["a caller that never returns", "a link that would wait 30 s", "the limit it was given"],
)
async def test_a_call_with_no_answer_is_timed_out_and_cancelled_at_the_executors_own_limit(
    limit_s: float, held_at_the_link: bool
) -> None:
    clock = FakeClock()
    caller = None if held_at_the_link else StubCaller(clock, every_call_takes=3600.0)
    rig = build_rig(caller, clock=clock, link_timeout_s=30.0, call_timeout_s=limit_s)
    rig.link.hold(CallService)
    running = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    await clock.advance(limit_s - 0.1)
    still_waiting = not running.done()
    await clock.advance(0.1)

    assert still_waiting
    assert report_of(running).outcomes == (_outcome(CallStatus.TIMED_OUT, "timeout"),)
    assert rig.link.service_calls == ()
    assert clock.sleepers == 0, "the call it gave up on was cancelled, not left waiting"
    assert caller is None or caller.cancelled == [Elm.kitchen_ceiling]


async def test_the_link_reports_a_dead_service_call_before_the_executors_backstop_falls_due() -> (
    None
):
    """The real link under `VoiceHa` with the contract's 5 s, and an executor with its DEFAULT
    limit. Were that 5 s too, its timer would fall due first, cancel the request, and the
    timeout would vanish from the link's telemetry.
    """
    harness = Harness()
    harness.transport.hold("call_service")
    clock, telemetry = harness.clock, harness.telemetry
    async with harness.running():
        connection_id = harness.link.connection_id
        assert connection_id is not None
        view = StaticHouseView(replace(elm_snapshot(clock), connection_id=connection_id))
        policy = elm_policy()
        never, audited = NeverRules.with_additions(policy.never), AuditedTargets.of(policy)
        voice = VoiceHa(
            harness.link, view, never, audited, telemetry, clock=clock, call_timeout_s=5.0
        )
        seal, minter = approval_authority()
        executor = Executor(voice, seal, InMemoryAuditSink(), clock, telemetry)
        action = approved_action(minter, lights_on(Elm.kitchen_ceiling))
        running = asyncio.ensure_future(executor.execute(action))

        await clock.advance(5.1)

        assert report_of(running).outcomes == (_outcome(CallStatus.TIMED_OUT, "timeout"),)
    (timed_out,) = telemetry.events_named(LogEvent.HA_REQUEST_TIMED_OUT)
    assert timed_out.fields == {"request": HaRequestKind.ACTUATE, "timeout_s": 5.0}
    labels = {"request": HaRequestKind.ACTUATE, "result": RequestResult.TIMED_OUT}
    assert telemetry.total(MetricName.HA_REQUESTS, **labels) == 1
    durations = [m.value for m in telemetry.metrics if m.metric is MetricName.HA_REQUEST_DURATION]
    assert durations[-1:] == [5.0]
    actuations = [
        span
        for span in telemetry.spans_named(SpanName.HA_REQUEST)
        if span.attributes["request"] is HaRequestKind.ACTUATE
    ]
    assert [span.attributes.get("result") for span in actuations] == [RequestResult.TIMED_OUT]
    assert len(telemetry.events_named(LogEvent.EXECUTOR_CALL_FAILED)) == 1


@pytest.mark.parametrize(
    ("error", "status", "error_code"),
    [
        (HaRequestTimeoutError("no reply"), CallStatus.TIMED_OUT, "timeout"),
        (HaRequestFailedError("invalid_format"), CallStatus.FAILED, "invalid_format"),
        (HouseUnavailableError("dropped"), CallStatus.UNAVAILABLE, "house_unavailable"),
        (HouseNotSyncedError("restarted"), CallStatus.UNAVAILABLE, "house_not_synced"),
        (NeverTierError(CEILING, "elm.door_release"), CallStatus.BLOCKED, "elm.door_release"),
        (UnauditedTargetError(CEILING, "unaudited_scene"), CallStatus.BLOCKED, "unaudited_scene"),
        (InvalidValueError("a call the facade turned away"), CallStatus.BLOCKED, "malformed_call"),
        (HouseError("a house error this build does not know"), CallStatus.FAILED, "HouseError"),
        (KeyError("a bug in the facade"), CallStatus.FAILED, "KeyError"),
    ],
)
async def test_every_error_of_the_actuation_role_becomes_an_outcome(
    error: Exception, status: CallStatus, error_code: str
) -> None:
    clock = FakeClock()
    rig = build_rig(StubCaller(clock, errors={Elm.kitchen_ceiling: error}), clock=clock)

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(status, error_code),)
    assert report.is_total_failure


async def test_an_entity_home_assistant_does_not_know_is_failed_with_its_code() -> None:
    rig = build_rig()

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(ATTIC)))

    assert report.outcomes == (EntityOutcome(ATTIC, LIGHT_ON, CallStatus.FAILED, "not_found"),)


async def test_a_lost_connection_is_unavailable() -> None:
    rig = build_rig()
    rig.link.disconnect()

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(CallStatus.UNAVAILABLE, "house_unavailable"),)


async def test_a_connection_that_drops_in_the_middle_of_a_call_is_unavailable() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    running = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    rig.link.disconnect()
    await rig.clock.settle()

    assert report_of(running).outcomes == (_outcome(CallStatus.UNAVAILABLE, "house_unavailable"),)


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (HaRequestFailedError("Entity not found: say the words"), CallStatus.FAILED),
        (HaRequestFailedError(""), CallStatus.FAILED),
        (HaRequestFailedError("x" * 65), CallStatus.FAILED),
        (NeverTierError(CEILING, "a rule id with spaces"), CallStatus.BLOCKED),
        (NeverTierError(CEILING, "r" * 65), CallStatus.BLOCKED),
        (
            AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError(),
            CallStatus.FAILED,
        ),
    ],
)
async def test_an_error_code_that_is_not_a_short_token_is_never_passed_on(
    error: Exception, status: CallStatus
) -> None:
    """Whatever the code came from: Home Assistant, a policy rule id, or a class name."""
    clock = FakeClock()
    rig = build_rig(StubCaller(clock, errors={Elm.kitchen_ceiling: error}), clock=clock)

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(status, "unknown_error"),)
    (logged,) = rig.telemetry.events_named(LogEvent.EXECUTOR_CALL_FAILED)
    assert logged.fields["error_code"] == "unknown_error"


# ------------------------------------------------------------------------------------------------
# One call per entity, four at a time, in dispatch order, and no entity can stop the others.
# ------------------------------------------------------------------------------------------------


async def test_every_entity_gets_a_call_of_its_own() -> None:
    rig = build_rig()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, COUNTER, TABLE)))

    assert [call.entity_ids for call in rig.link.service_calls] == [
        (CEILING,),
        (COUNTER,),
        (TABLE,),
    ]


async def test_the_data_policy_approved_travels_with_every_single_call() -> None:
    rig = build_rig()
    dimmed = ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, COUNTER), {"brightness_pct": 40})

    await rig.executor.execute(approved_action(rig.minter, (dimmed,)))

    assert [dict(call.data) for call in rig.link.service_calls] == [{"brightness_pct": 40}] * 2


async def test_one_failing_entity_never_stops_the_others() -> None:
    rig = build_rig()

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
    rig = build_rig(caller, clock=clock)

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
    rig = build_rig(caller, clock=clock)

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
    rig = build_rig(caller, clock=clock)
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
    rig = build_rig()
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


@pytest.mark.parametrize("bound", [4, 2], ids=["the default of four", "the bound it was given"])
async def test_no_more_calls_than_the_bound_are_in_flight_at_once_and_they_start_in_order(
    bound: int,
) -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=1.0)
    rig = build_rig(caller, clock=clock, max_concurrent=bound)
    running = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))

    started_at_once = list(caller.started)
    await clock.advance(len(TWELVE_LIGHTS) / bound)

    assert started_at_once == list(TWELVE_LIGHTS[:bound])
    assert caller.started == list(TWELVE_LIGHTS)
    assert caller.peak == bound
    assert report_of(running).is_complete


async def test_a_slow_entity_holds_one_place_not_the_queue() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, seconds={TWELVE_LIGHTS[0]: 3600.0})
    rig = build_rig(caller, clock=clock)

    running = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))

    await clock.advance(1)
    finished_while_the_slow_one_hangs = list(caller.finished)
    await clock.advance(4)

    assert finished_while_the_slow_one_hangs == list(TWELVE_LIGHTS[1:])
    assert report_of(running).failed_ids == (TWELVE_LIGHTS[0],)


async def test_a_failure_in_the_first_batch_does_not_stop_the_later_batches() -> None:
    rig = build_rig()
    rig.link.fail_next(CallService, HaRequestFailedError("unknown_error"), times=4)

    report = await rig.executor.execute(witnessed(rig.minter, *TWELVE_LIGHTS))

    assert report.failed_ids == TWELVE_LIGHTS[:4]
    assert report.executed_ids == TWELVE_LIGHTS[4:]
    assert rig.state_of(Elm.lounge_lamp) == "on"


# ------------------------------------------------------------------------------------------------
# Two runs at once. Each has its own queue, and a call takes its turn on its entity in run order.
# ------------------------------------------------------------------------------------------------

STUDY = TWELVE_LIGHTS[8]
"""The ninth of twelve: it waits for the third batch of four."""


async def test_a_correction_in_the_next_breath_is_what_the_light_ends_as() -> None:
    """ "All the lights on ... no, not the study." On a hub that takes a second per call the
    first run needs three seconds; the correction comes after half a second, under its own key.
    """
    rig = build_rig(link_timeout_s=10.0, call_timeout_s=11.0)
    rig.link.answer_late(CallService, 1.0)  # carried out at once, acknowledged a second later
    everything = await rig.running(witnessed(rig.minter, *TWELVE_LIGHTS))
    await rig.clock.advance(0.5)
    study_off = (ServiceCall(HouseService.LIGHT_TURN_OFF, (STUDY,)),)
    correction = await rig.running(
        approved_action(rig.minter, study_off, idempotency_key="turn-2-call-1")
    )
    await rig.clock.advance(5)

    assert report_of(everything).is_complete
    assert report_of(correction).is_complete
    assert rig.state_of(STUDY) == "off", "the last thing the person asked for"

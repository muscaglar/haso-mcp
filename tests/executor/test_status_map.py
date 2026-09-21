"""What a service call can raise, and the outcome each becomes. None of it raises from execute()."""

from __future__ import annotations

import pytest

from haso_house.domain.execution import CallStatus, EntityOutcome
from haso_house.domain.ha_requests import CallService
from haso_house.domain.services import HouseService
from haso_house.ports.actuation_path import HouseNotSyncedError
from haso_house.ports.ha_link import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseUnavailableError,
)
from haso_house.ports.ha_roles import NeverTierError, UnauditedTargetError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import approved_action
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import FakeClock
from tests.executor.rig import (
    ATTIC,
    AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError,
    StubCaller,
    bench,
    lights_on,
    report_of,
)

LIGHT_ON = HouseService.LIGHT_TURN_ON
CEILING = Elm.kitchen_ceiling


def _outcome(status: CallStatus, error_code: str | None) -> EntityOutcome:
    return EntityOutcome(Elm.kitchen_ceiling, LIGHT_ON, status, error_code)


async def test_an_accepted_call_is_executed() -> None:
    rig = bench()

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(CallStatus.EXECUTED, None),)
    assert rig.state_of(Elm.kitchen_ceiling) == "on"
    assert report.is_complete


async def test_a_call_with_no_answer_after_five_seconds_is_timed_out_and_is_cancelled() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=3600.0)
    rig = bench(caller, clock=clock)
    running = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    await clock.advance(4.9)
    still_waiting = not running.done()
    await clock.advance(0.1)

    assert still_waiting
    assert report_of(running).outcomes == (_outcome(CallStatus.TIMED_OUT, "timeout"),)
    assert caller.cancelled == [Elm.kitchen_ceiling]
    assert clock.sleepers == 0


async def test_the_executors_limit_holds_even_when_the_link_would_wait_longer() -> None:
    rig = bench(link_timeout_s=30.0)
    rig.link.hold(CallService)
    running = await rig.running(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    await rig.clock.advance(5)

    assert report_of(running).outcomes == (_outcome(CallStatus.TIMED_OUT, "timeout"),)
    assert rig.link.service_calls == ()


@pytest.mark.parametrize(
    ("error", "status", "error_code"),
    [
        (HaRequestTimeoutError("no reply"), CallStatus.TIMED_OUT, "timeout"),
        (HaRequestFailedError("invalid_format"), CallStatus.FAILED, "invalid_format"),
        (HouseUnavailableError("dropped"), CallStatus.UNAVAILABLE, "house_unavailable"),
        (HouseNotSyncedError("restarted"), CallStatus.UNAVAILABLE, "house_not_synced"),
        (NeverTierError(CEILING, "elm.door_release"), CallStatus.BLOCKED, "elm.door_release"),
        (UnauditedTargetError(CEILING, "unaudited_scene"), CallStatus.BLOCKED, "unaudited_scene"),
        (HouseError("a house error this build does not know"), CallStatus.FAILED, "HouseError"),
        (KeyError("a bug in the facade"), CallStatus.FAILED, "KeyError"),
    ],
)
async def test_every_error_of_the_actuation_role_becomes_an_outcome(
    error: Exception, status: CallStatus, error_code: str
) -> None:
    clock = FakeClock()
    rig = bench(StubCaller(clock, errors={Elm.kitchen_ceiling: error}), clock=clock)

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(status, error_code),)
    assert report.is_total_failure


async def test_an_entity_home_assistant_does_not_know_is_failed_with_its_code() -> None:
    rig = bench()

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(ATTIC)))

    assert report.outcomes == (EntityOutcome(ATTIC, LIGHT_ON, CallStatus.FAILED, "not_found"),)


async def test_a_lost_connection_is_unavailable() -> None:
    rig = bench()
    rig.link.disconnect()

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(CallStatus.UNAVAILABLE, "house_unavailable"),)


async def test_a_connection_that_drops_in_the_middle_of_a_call_is_unavailable() -> None:
    rig = bench()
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
    rig = bench(StubCaller(clock, errors={Elm.kitchen_ceiling: error}), clock=clock)

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.outcomes == (_outcome(status, "unknown_error"),)
    (logged,) = rig.telemetry.events_named(LogEvent.EXECUTOR_CALL_FAILED)
    assert logged.fields["error_code"] == "unknown_error"

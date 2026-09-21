"""How an execution report becomes the answer: ok, partial, failed, replayed, clamped."""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain.actions import ActionKind, ActRequest, TargetSelector
from haso_house.domain.approved import ApprovedAction
from haso_house.domain.decisions import EntityAction, ValueAdjustment
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.execution import ExecutionReport
from haso_house.domain.ids import EntityId, IdempotencyKey
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.ports.actuation_path import IdempotencyConflictError
from haso_house.testing.elm_cottage import Elm
from haso_house.usecases.control import ControlService
from tests.usecases_actuation.doubles import JournalingRunner
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final, routine, turn_on

BOTH = (Elm.kitchen_ceiling, Elm.hallway_ceiling)


async def test_some_failures_are_partial_and_say_so() -> None:
    rig = Rig()
    rig.approves(*BOTH)
    rig.runner.failing = {Elm.hallway_ceiling}

    envelope = final(await rig.control.act(ctx(), turn_on(*BOTH), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.PARTIAL,
        ReasonCode.SOME_CALLS_FAILED,
    )
    assert envelope.say == "I did some of that, but not everything responded."
    assert envelope.detail == {
        "changed": [Elm.kitchen_ceiling],
        "failed": [Elm.hallway_ceiling],
        "replayed": False,
    }


async def test_total_failure_is_unavailable_and_carries_no_detail() -> None:
    rig = Rig()
    rig.approves(*BOTH)
    rig.runner.failing = set(BOTH)

    envelope = final(await rig.control.act(ctx(), turn_on(*BOTH), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.EXECUTION_FAILED,
    )
    assert envelope.detail is None
    assert envelope.say == "I tried, but it didn't respond."


async def test_a_routine_that_failed_does_not_say_its_sentence() -> None:
    rig = Rig()
    rig.approves(Elm.goodnight, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)
    rig.runner.failing = {Elm.goodnight}

    envelope = final(await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), FIRST))

    assert envelope.reason is ReasonCode.EXECUTION_FAILED
    assert envelope.say != "Good night."


async def test_only_a_complete_run_says_the_routines_sentence() -> None:
    # "Good night." after half a routine would tell the person that everything is locked up.
    rig = Rig()
    welcome = EntityId("script.welcome_home")
    rig.approves(
        Elm.goodnight, welcome, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE
    )
    rig.runner.failing = {welcome}

    envelope = final(await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), FIRST))

    assert envelope.reason is ReasonCode.SOME_CALLS_FAILED
    assert envelope.say == "I did some of that, but not everything responded."
    assert envelope.detail == {"routine": "goodnight", "replayed": False}


async def test_a_clamped_value_is_reported_with_the_clamp_that_changed_it() -> None:
    rig = Rig()
    rig.approves(
        Elm.lounge_thermostat,
        service=HouseService.CLIMATE_SET_TEMPERATURE,
        data={"temperature": 21.0},
        adjustment=ValueAdjustment("elm.heating", requested=28.0, applied=21.0),
    )
    warmer = ActRequest(
        ActionKind.SET_TEMPERATURE,
        TargetSelector((Elm.lounge_thermostat,)),
        IdempotencyKey("turn-1-call-1"),
        value=28.0,
    )

    envelope = final(await rig.control.act(ctx(), warmer, FIRST))

    assert envelope.status is EnvelopeStatus.OK
    assert envelope.detail == {
        "changed": [Elm.lounge_thermostat],
        "failed": [],
        "replayed": False,
        "clamped": {"clamp_id": "elm.heating", "requested": 28.0, "applied": 21.0},
    }
    work = rig.policy.evaluations[0].proposal.work
    assert isinstance(work, EntityAction)
    assert (work.kind, work.value, work.unit) == (ActionKind.SET_TEMPERATURE, 28.0, None)


class _ReplayingRunner(JournalingRunner):
    """Answers like an executor that found the request in its idempotency cache."""

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        return replace(await super().execute(action), replayed=True)


async def test_a_replayed_report_is_ok_and_marked_as_replayed() -> None:
    rig = Rig()
    runner = _ReplayingRunner(rig.clock, rig.journal, rig.telemetry)
    rig.control = ControlService(replace(rig.deps, runner=runner), rig.lookup, routines=())
    rig.approves(Elm.kitchen_ceiling)

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert envelope.status is EnvelopeStatus.OK
    assert envelope.detail == {"changed": [Elm.kitchen_ceiling], "failed": [], "replayed": True}


async def test_a_reused_idempotency_key_with_other_arguments_is_refused() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.runner.error = IdempotencyConflictError("the key was used with other arguments")

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.IDEMPOTENCY_CONFLICT,
    )
    assert len(rig.guard.concluded) == 1

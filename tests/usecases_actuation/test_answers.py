"""How what happened becomes the answer.

When nothing runs: a house that is down, nothing there (NO EXISTENCE ORACLE), and policy's no.
When something ran, its execution report: ok, partial, failed, replayed, clamped.
"""

from __future__ import annotations

import json

import pytest

from haso_house.domain import (
    ActionKind,
    ActRequest,
    AuditKind,
    DecisionOutcome,
    EntityAction,
    EntityId,
    EntityLimits,
    EntryPoint,
    EnvelopeStatus,
    HouseService,
    IdempotencyKey,
    ReasonCode,
    TargetSelector,
    Tier,
    ToolOutcome,
    ValueAdjustment,
)
from haso_house.ports import HouseUnavailableError, IdempotencyConflictError
from haso_house.testing import Elm, elm_snapshot
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final, routine, turn_on

GHOST = EntityId("light.no_such_light")


def _wire(outcome: ToolOutcome) -> str:
    return json.dumps(final(outcome).to_wire(), sort_keys=True)


async def test_an_unsynced_house_is_unavailable_and_nothing_is_resolved_or_decided() -> None:
    rig = Rig()
    rig.house.replace(None)

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_NOT_SYNCED,
    )
    assert rig.journal == ["admit", "observe", "snapshot", "conclude"]


async def test_a_disconnected_house_is_unavailable() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.runner.error = HouseUnavailableError("the link went down")

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_UNAVAILABLE,
    )
    assert len(rig.guard.concluded) == 1


async def test_a_selector_that_names_nothing_is_an_invalid_argument_and_never_a_decision() -> None:
    rig = Rig()
    nothing = ActRequest(ActionKind.TURN_ON, TargetSelector(), IdempotencyKey("turn-1-call-1"))

    envelope = final(await rig.control.act(ctx(), nothing, FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.INVALID_ARGUMENTS,
    )
    assert rig.policy.evaluations == []
    assert rig.audit.records == []


@pytest.mark.parametrize(
    "request_",
    [
        pytest.param(turn_on(GHOST), id="unknown entity"),
        pytest.param(turn_on(area="attic"), id="unknown area"),
        pytest.param(turn_on(area="kitchen", domain="cover"), id="no match"),
    ],
)
async def test_whatever_does_not_resolve_is_a_spoken_miss(request_: ActRequest) -> None:
    rig = Rig()

    envelope = final(await rig.control.act(ctx(), request_, FIRST))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert envelope.say == "I couldn't find anything like that."
    assert envelope.detail is None
    assert rig.policy.evaluations == []
    assert rig.runner.executed == []


async def test_nothing_there_is_a_decision_on_the_trail_like_not_yours_is() -> None:
    rig = Rig()

    await rig.control.act(ctx(), turn_on(GHOST), FIRST)

    (record,) = rig.records(AuditKind.DECISION)
    assert (record.outcome, record.reason) == (DecisionOutcome.REFUSED, ReasonCode.NO_MATCH)
    assert (record.decision_id, record.serial) == ("decision-1", 7)
    assert (record.entity_ids, record.tier, record.policy_hash) == ((), None, None)
    assert (record.tainted, record.wake_word, record.tool) == (False, True, "act")


async def test_red_team_out_of_scope_and_absent_are_byte_identical_on_the_wire() -> None:
    # A stolen kitchen key probes the study: the server rack exists, the ghost does not. If the
    # two answers differed in ANY byte, a refusal would be a way to map the house.
    rig = Rig()
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    exists_but_out_of_scope = await rig.control.act(ctx(), turn_on(Elm.server_rack), FIRST)
    does_not_exist = await rig.control.act(ctx(), turn_on(GHOST), FIRST)

    assert _wire(exists_but_out_of_scope) == _wire(does_not_exist)
    assert final(exists_but_out_of_scope) == final(does_not_exist)
    assert "out_of_scope" not in _wire(exists_but_out_of_scope)
    assert rig.runner.executed == []


async def test_red_team_not_yours_and_not_there_cost_the_same_work() -> None:
    # "Not yours" pays for a write to the audit trail, tens of milliseconds on an SD card. If
    # "not there" answered without one, a key on the same machine could tell the two by the clock.
    yours_not, there_not = Rig(), Rig()
    yours_not.refuses(ReasonCode.OUT_OF_SCOPE)

    await yours_not.control.act(ctx(), turn_on(Elm.server_rack), FIRST)
    await there_not.control.act(ctx(), turn_on(GHOST), FIRST)

    assert [step for step in yours_not.journal if step != "evaluate"] == there_not.journal
    assert "audit:decision" in there_not.journal


async def test_red_team_a_failing_trail_does_not_turn_a_refusal_into_a_map_of_the_house() -> None:
    # With the disk full, "not yours" fails closed: audit_unavailable. Were "not there" still
    # answered no_match, the difference would say what exists for as long as the fault lasts.
    rig = Rig()
    rig.refuses(ReasonCode.OUT_OF_SCOPE)
    rig.audit.failing = True

    exists_but_out_of_scope = await rig.control.act(ctx(), turn_on(Elm.server_rack), FIRST)
    does_not_exist = await rig.control.act(ctx(), turn_on(GHOST), FIRST)

    assert _wire(exists_but_out_of_scope) == _wire(does_not_exist)
    assert final(does_not_exist).reason is ReasonCode.AUDIT_UNAVAILABLE


async def test_the_decision_record_keeps_the_true_reason_for_an_operator() -> None:
    rig = Rig()
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    await rig.control.act(ctx(), turn_on(Elm.server_rack), FIRST)

    (record,) = rig.records(AuditKind.DECISION)
    assert (record.outcome, record.reason) == (DecisionOutcome.REFUSED, ReasonCode.OUT_OF_SCOPE)
    assert record.entity_ids == (Elm.server_rack,)
    assert (record.tier, record.policy_hash, record.services) == (None, None, ())
    assert rig.guard.concluded[0].envelope.reason is ReasonCode.NO_MATCH


async def test_a_never_refusal_names_only_what_policy_says_the_caller_named_itself() -> None:
    rig = Rig()
    rig.refuses(ReasonCode.NEVER_TIER, tier=Tier.NEVER, blocked=(Elm.front_door,))
    rig.refuses(ReasonCode.NEVER_TIER, tier=Tier.NEVER)

    named = final(await rig.control.act(ctx(), turn_on(Elm.front_door), FIRST))
    described = final(await rig.control.act(ctx(), turn_on(area="hallway"), FIRST))

    assert (named.status, named.reason) == (EnvelopeStatus.REFUSED, ReasonCode.NEVER_TIER)
    assert named.detail == {"blocked": [Elm.front_door]}
    assert described.reason is ReasonCode.NEVER_TIER
    assert described.detail is None
    assert rig.records(AuditKind.DECISION)[0].tier is Tier.NEVER


async def test_too_many_targets_tells_the_limit_and_never_how_many_matched() -> None:
    rig = Rig()
    rig.refuses(ReasonCode.TOO_MANY_TARGETS)

    envelope = final(await rig.control.act(ctx(), turn_on(area="*", domain="light"), FIRST))

    assert envelope.reason is ReasonCode.TOO_MANY_TARGETS
    assert envelope.detail == {"limit": 12}
    assert len(rig.records(AuditKind.DECISION)[0].entity_ids) == 14


async def test_too_many_targets_tells_the_cap_the_owner_chose_and_the_trail_what_was_counted() -> (
    None
):
    rig = Rig(limits=EntityLimits(16, 20))
    rig.refuses(ReasonCode.TOO_MANY_TARGETS, counted=23)

    envelope = final(await rig.control.act(ctx(), turn_on(area="*", domain="light"), FIRST))

    assert envelope.detail == {"limit": 20}
    assert rig.records(AuditKind.DECISION)[0].entity_count == 23  # for the operator alone


@pytest.mark.parametrize("known", [True, False], ids=["lights of the house", "ids of nothing"])
async def test_more_written_ids_than_the_cap_are_refused_before_the_house_is_asked(
    known: bool,
) -> None:
    # Twelve of its own lights and ONE foreign id: were the list resolved first, "too many" or
    # "nothing there" would tell a caller whether that one id exists.
    rig = Rig()
    real = [entity_id for entity_id in elm_snapshot(rig.clock).entities if "light." in entity_id]
    thirteen = real[:13] if known else [EntityId(f"light.nothing_{n}") for n in range(13)]

    envelope = final(await rig.control.act(ctx(), turn_on(*thirteen), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.TOO_MANY_TARGETS,
    )
    assert envelope.detail == {"limit": 12}
    assert "resolve" not in rig.journal and "evaluate" not in rig.journal
    assert rig.journal[-1] == "conclude"


async def test_as_many_written_ids_as_the_cap_are_resolved_and_put_to_policy() -> None:
    rig = Rig()
    rig.refuses(ReasonCode.WITNESS_UNAVAILABLE, tier=Tier.WITNESS, counted=12)
    lights = [entity_id for entity_id in elm_snapshot(rig.clock).entities if "light." in entity_id]

    envelope = final(await rig.control.act(ctx(), turn_on(*lights[:12]), FIRST))

    assert envelope.reason is ReasonCode.WITNESS_UNAVAILABLE
    assert rig.records(AuditKind.DECISION)[0].entity_count == 12


async def test_a_refusal_that_policy_worded_by_its_cause_is_spoken_in_those_words() -> None:
    rig = Rig()
    told = "That's 11 things at once. From here I can do up to 6 at a time."
    rig.refuses(ReasonCode.WITNESS_UNAVAILABLE, tier=Tier.WITNESS, counted=11, say=told)

    envelope = final(await rig.control.act(ctx(), turn_on(area="kitchen", domain="light"), FIRST))

    assert (envelope.status, envelope.reason, envelope.say, envelope.detail) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.WITNESS_UNAVAILABLE,
        told,
        None,
    )
    assert rig.records(AuditKind.DECISION)[0].reason is ReasonCode.WITNESS_UNAVAILABLE


@pytest.mark.parametrize(
    "reason",
    [ReasonCode.TAINTED_SESSION, ReasonCode.UNSUPPORTED_ACTION, ReasonCode.WITNESS_UNAVAILABLE],
)
async def test_any_other_refusal_is_passed_on_in_its_default_words(reason: ReasonCode) -> None:
    rig = Rig()
    rig.refuses(reason)

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert (envelope.status, envelope.reason, envelope.detail) == (
        EnvelopeStatus.REFUSED,
        reason,
        None,
    )
    assert envelope.say
    assert rig.runner.executed == []
    assert rig.journal[-2:] == ["audit:decision", "conclude"]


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


WELCOME = EntityId("script.welcome_home")


@pytest.mark.parametrize(
    ("failing", "reason", "say", "detail"),
    [
        pytest.param(
            {Elm.goodnight, WELCOME},
            ReasonCode.EXECUTION_FAILED,
            "I tried, but it didn't respond.",
            None,
            id="nothing ran",
        ),
        pytest.param(
            {WELCOME},
            ReasonCode.SOME_CALLS_FAILED,
            "I did some of that, but not everything responded.",
            {"routine": "goodnight", "replayed": False},
            id="half of it ran",
        ),
    ],
)
async def test_only_a_complete_run_says_the_routines_sentence(
    failing: set[EntityId], reason: ReasonCode, say: str, detail: dict[str, object] | None
) -> None:
    # "Good night." after half a routine would tell the person that everything is locked up.
    # (The complete run, and its sentence, is in test_first_round_order.py.)
    rig = Rig()
    rig.approves(
        Elm.goodnight, WELCOME, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE
    )
    rig.runner.failing = failing

    envelope = final(await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), FIRST))

    assert (envelope.reason, envelope.say, envelope.detail) == (reason, say, detail)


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


async def test_a_replayed_report_is_ok_and_marked_as_replayed() -> None:
    rig = Rig()
    rig.runner.replaying = True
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

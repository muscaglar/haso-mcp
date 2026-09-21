"""What is answered when nothing runs: a house that is down, nothing there, and policy's no."""

from __future__ import annotations

import json

import pytest

from haso_house.domain.actions import ActionKind, ActRequest, TargetSelector
from haso_house.domain.audit import AuditKind
from haso_house.domain.confirmation import ToolOutcome
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.ids import EntityId, IdempotencyKey
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.ports.ha_link import HouseUnavailableError
from haso_house.testing.elm_cottage import Elm
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final, turn_on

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


async def test_a_selector_that_names_nothing_is_an_invalid_argument() -> None:
    rig = Rig()
    nothing = ActRequest(ActionKind.TURN_ON, TargetSelector(), IdempotencyKey("turn-1-call-1"))

    envelope = final(await rig.control.act(ctx(), nothing, FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.INVALID_ARGUMENTS,
    )
    assert rig.policy.evaluations == []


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


async def test_a_request_that_names_nothing_was_never_a_decision() -> None:
    rig = Rig()
    nothing = ActRequest(ActionKind.TURN_ON, TargetSelector(), IdempotencyKey("turn-1-call-1"))

    await rig.control.act(ctx(), nothing, FIRST)

    assert rig.audit.records == []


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

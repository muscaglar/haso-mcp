"""Policy says "once confirmed": a challenge is issued, bound and audited, and NOTHING has run."""

from __future__ import annotations

from datetime import timedelta

from haso_house.domain.audit import AuditEvent, AuditKind
from haso_house.domain.challenges import ChallengeBinding, ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.ids import ChallengeId, ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.testing.elm_cottage import Elm
from tests.usecases_actuation.rig import FIRST, HASH, Rig, ctx, final, pending, routine, turn_on

LOUNGE = (Elm.lounge_lamp, Elm.lounge_blind)


async def test_a_challenge_is_bound_to_client_tool_digest_kind_sorted_ids_and_policy_hash() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_lamp, Elm.lounge_blind, Elm.lounge_lamp)
    request = turn_on(*LOUNGE)

    answer = pending(await rig.control.act(ctx(), request, FIRST))

    assert answer.challenge.binding == ChallengeBinding(
        ClientId("kitchen-node"),
        EntryPoint.ACT,
        request.digest,
        ConfirmationKind.WITNESS,
        (Elm.lounge_blind, Elm.lounge_lamp),
        HASH,
    )
    assert answer.challenge.prompt == "Press the button."
    assert rig.challenges.pending == {answer.challenge.challenge_id: answer.challenge}


async def test_the_answer_is_the_standard_pending_confirmation_and_nothing_has_run() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)

    answer = pending(await rig.control.act(ctx(), turn_on(Elm.lounge_blind), FIRST))

    assert rig.journal == [
        "admit",
        "observe",
        "snapshot",
        "resolve",
        "evaluate",
        "audit:decision",
        "try_mint",
        "issue",
        "audit:challenge/minted",
        "conclude",
    ]
    assert rig.runner.executed == []
    envelope = answer.envelope
    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.NEEDS_CONFIRMATION,
        ReasonCode.WITNESS_REQUIRED,
    )
    assert envelope.say == "Press the button."
    assert envelope.detail == {"kind": "witness", "expires_in_s": 45}
    assert rig.guard.concluded[0].envelope is envelope


async def test_a_soft_challenge_asks_the_client_to_ask_the_person() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)

    answer = pending(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert answer.envelope.reason is ReasonCode.SOFT_CONFIRMATION_REQUIRED
    assert answer.envelope.detail == {"kind": "soft", "expires_in_s": 45}
    assert answer.challenge.binding.kind is ConfirmationKind.SOFT


async def test_the_decision_and_the_mint_are_both_on_the_audit_trail() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)

    answer = pending(await rig.control.act(ctx(), turn_on(Elm.lounge_blind), FIRST))

    (decided,) = rig.records(AuditKind.DECISION)
    assert decided.outcome is DecisionOutcome.NEEDS_CONFIRMATION
    assert (decided.tier, decided.policy_hash) == (Tier.WITNESS, HASH)
    assert decided.entity_ids == (Elm.lounge_blind,)
    (minted,) = rig.records(AuditKind.CHALLENGE, AuditEvent.MINTED)
    assert minted.challenge_id == answer.challenge.challenge_id == ChallengeId("challenge-1")
    assert (minted.client_id, minted.tool) == (ClientId("kitchen-node"), EntryPoint.ACT)
    assert minted.request_id == "request-1"
    assert minted.reason is None


async def test_a_routine_is_bound_to_the_script_policy_resolved_for_it() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.goodnight)

    answer = pending(await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), FIRST))

    binding = answer.challenge.binding
    assert (binding.tool, binding.entity_ids) == (EntryPoint.RUN_ROUTINE, (Elm.goodnight,))
    assert binding.args_digest == routine().digest
    assert rig.records(AuditKind.DECISION)[0].entity_ids == (Elm.goodnight,)


async def test_a_transport_that_cannot_confirm_is_refused_and_nothing_is_issued() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    legacy = ConfirmationRound(supported=False)

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), legacy))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CONFIRMATION_UNSUPPORTED,
    )
    assert rig.challenges.pending == {}
    assert "try_mint" not in rig.journal
    assert rig.records(AuditKind.CHALLENGE) == []


async def test_a_legacy_transport_still_runs_what_needs_no_confirmation() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    legacy = ConfirmationRound(supported=False)

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), legacy))

    assert envelope.status is EnvelopeStatus.OK


async def test_an_exhausted_mint_bucket_is_refused_and_nothing_is_issued() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    rig.limiter.mints_left = 0

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.lounge_blind), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CHALLENGE_MINT_LIMITED,
    )
    assert rig.challenges.pending == {}
    assert "issue" not in rig.journal
    assert rig.runner.executed == []


async def test_a_mint_record_that_cannot_be_written_does_not_undo_the_challenge() -> None:
    # Records written after the fact that fail are the sink's to log and count; the answer stands.
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    rig.audit.failing_kinds = {AuditKind.CHALLENGE}

    answer = pending(await rig.control.act(ctx(), turn_on(Elm.lounge_blind), FIRST))

    assert answer.challenge.challenge_id in rig.challenges.pending
    assert answer.challenge.deadline - rig.clock.now() == timedelta(seconds=45)

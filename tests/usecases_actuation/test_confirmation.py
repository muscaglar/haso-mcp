"""Confirmation, both rounds of it.

Policy says "once confirmed": a challenge is issued, bound and audited, and NOTHING has run.
Once confirmed: client re-checked, challenge consumed FIRST, then decided again from scratch.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from haso_house.domain import (
    LONG_POLL_S,
    AuditEvent,
    AuditKind,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    ConfirmationRound,
    DecisionId,
    DecisionOutcome,
    EntryPoint,
    EnvelopeStatus,
    EvidenceKind,
    HouseService,
    ReasonCode,
    SoftAnswer,
    SoftConfirmation,
    Tier,
)
from haso_house.testing import Elm, elm_snapshot
from tests.usecases_actuation.rig import (
    BLIND,
    FIRST,
    HASH,
    LIGHT,
    Rig,
    answered,
    ctx,
    final,
    open_challenge,
    pending,
    retry_of,
    routine,
    turn_on,
)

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


YES = SoftAnswer.ACCEPTED


async def test_a_soft_yes_runs_the_action_after_consuming_and_deciding_again() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.approves(Elm.kitchen_ceiling)

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert rig.journal == [
        "admit:free",
        "observe",
        "retry",
        "client",
        "consume",
        "audit:challenge/consumed",
        "snapshot",
        "resolve",
        "evaluate",
        "audit:decision",
        "execute",
        "conclude",
    ]
    assert envelope.status is EnvelopeStatus.OK
    assert envelope.detail == {"changed": [Elm.kitchen_ceiling], "failed": [], "replayed": False}
    assert rig.challenges.pending == {}
    assert rig.guard.charged == []


async def test_the_second_decision_is_made_on_a_new_snapshot() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.house.replace(elm_snapshot(rig.clock, generation=2))
    rig.approves(Elm.kitchen_ceiling)

    await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES))

    assert rig.house.taken == 2
    assert [asked.snapshot.generation for asked in rig.policy.evaluations] == [1, 2]
    assert rig.journal.index("consume") < rig.journal.index("snapshot")


async def test_the_proof_is_the_one_the_ledger_handed_out_never_one_made_here() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)
    await rig.clock.advance(3)
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )

    envelope = final(await rig.control.act(ctx(), BLIND, retry_of(challenge)))

    assert envelope.status is EnvelopeStatus.OK
    first, second = rig.policy.evaluations
    assert first.proof is None
    assert second.proof is evidence
    assert second.proposal.decision_id == DecisionId("decision-2")
    assert second.ref == first.ref
    assert [action.proof for action in rig.runner.executed] == [evidence]


async def test_a_soft_yes_is_stamped_by_the_ledger() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.approves(Elm.kitchen_ceiling)

    await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES))

    proof = rig.policy.evaluations[1].proof
    assert proof == SoftConfirmation(challenge.challenge_id, rig.clock.now())


async def test_the_audit_trail_links_the_challenge_its_evidence_and_the_second_decision() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)
    await rig.clock.advance(3)
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )

    await rig.control.act(ctx(), BLIND, retry_of(challenge))

    (consumed,) = rig.records(AuditKind.CHALLENGE, AuditEvent.CONSUMED)
    assert consumed.challenge_id == challenge.challenge_id
    assert consumed.evidence_kind is EvidenceKind.ENTITY_EDGE
    assert consumed.evidence_entity == Elm.kitchen_button
    asked, confirmed = rig.records(AuditKind.DECISION)
    assert (asked.challenge_id, confirmed.challenge_id) == (None, challenge.challenge_id)
    assert (asked.decision_id, confirmed.decision_id) == ("decision-1", "decision-2")
    assert confirmed.services == ("cover.open_cover",)


async def test_evidence_that_arrives_during_the_long_poll_confirms_at_its_end() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(4)
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )
    await rig.clock.advance(LONG_POLL_S - 4)

    assert final(answered(call)).status is EnvelopeStatus.OK
    assert rig.journal[2:6] == ["retry", "wait", "client", "consume"]


async def test_a_house_that_lost_its_sync_while_waiting_is_unavailable() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.house.replace(None)

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert envelope.reason is ReasonCode.HOUSE_NOT_SYNCED
    assert rig.challenges.pending == {}
    assert len(rig.guard.concluded) == 2


async def test_the_second_decision_fails_closed_on_the_audit_trail_too() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.approves(Elm.kitchen_ceiling)
    rig.audit.failing_kinds = {AuditKind.DECISION}

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert envelope.reason is ReasonCode.AUDIT_UNAVAILABLE
    assert rig.runner.executed == []


async def test_a_deadline_that_passes_between_the_evidence_and_the_consume_is_charged() -> None:
    rig = Rig()
    # The button is pressed in the last second, and the long-poll ends exactly at the deadline.
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)
    await rig.clock.advance(40)

    call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(4)
    rig.press_the_button()
    await rig.clock.advance(1)

    assert final(answered(call)).reason is ReasonCode.CHALLENGE_EXPIRED
    assert rig.journal[2:] == [
        "retry",
        "wait",
        "client",
        "consume",
        "charge",
        "audit:challenge/refused",
        "conclude",
    ]
    assert rig.runner.executed == []

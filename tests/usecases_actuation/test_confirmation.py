"""Once confirmed: client re-checked, challenge consumed FIRST, then decided again from scratch."""

from __future__ import annotations

import asyncio

from haso_house.domain.audit import AuditEvent, AuditKind
from haso_house.domain.challenges import LONG_POLL_S, ConfirmationKind
from haso_house.domain.confirmation import SoftAnswer
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.evidence import EvidenceKind, SoftConfirmation
from haso_house.domain.ids import DecisionId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.testing.elm_cottage import Elm, elm_snapshot
from tests.usecases_actuation.rig import (
    BLIND,
    LIGHT,
    Rig,
    answered,
    ctx,
    final,
    open_challenge,
    retry_of,
)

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

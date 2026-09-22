"""What changed while somebody walked to the button: the client, the targets, or the policy.

Any of it cancels the action. The challenge was bound to one client, one set of targets and one
policy, and a confirmation of that says nothing about anything else.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

import pytest

from haso_house.domain import (
    LONG_POLL_S,
    AuditEvent,
    AuditKind,
    Client,
    ClientLimits,
    ClientsDocument,
    ConfirmationKind,
    DecisionOutcome,
    EnvelopeStatus,
    HaConnectionId,
    HouseService,
    HouseSnapshot,
    PolicyHash,
    ReasonCode,
    SoftAnswer,
    Tier,
    WitnessScope,
)
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    Elm,
    client_entry,
    clients_document,
    elm_snapshot,
    kitchen_node,
    voice_client,
)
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


def _without(snapshot: HouseSnapshot, entity_id: str) -> HouseSnapshot:
    """The house after a resync in which one entity disappeared."""
    return HouseSnapshot.build(
        entities=[e for e in snapshot.entities.values() if e.entity_id != entity_id],
        areas=snapshot.areas.values(),
        states=snapshot.states.values(),
        synced_at=snapshot.synced_at,
        connection_id=HaConnectionId("fake-connection-2"),
        generation=snapshot.generation + 1,
    )


def _revoked(*, suspended: bool) -> ClientsDocument:
    """clients.yaml after its owner dealt with a stolen node: the entry suspended, or deleted."""
    if not suspended:
        return clients_document(serial=4)
    gone = voice_client("kitchen-node", area="kitchen", suspended=True)
    return clients_document(client_entry(gone, KITCHEN_NODE_KEY), serial=4)


def _edited(client: Client) -> ClientsDocument:
    """clients.yaml after its owner edited the kitchen node's entry and the server reloaded it."""
    return clients_document(client_entry(client, KITCHEN_NODE_KEY), serial=4)


CHANGES = {
    "suspended": (_revoked(suspended=True), ReasonCode.CLIENT_SUSPENDED),
    "removed": (_revoked(suspended=False), ReasonCode.CLIENT_SUSPENDED),
    # The owner cannot find the stolen node's entry fast enough to delete it, so they take the
    # lounge out of what it may reach. The entry is not suspended; but the call was authenticated
    # as the OLD client, and deciding again as that client would act with a reach nobody grants
    # any more (the policy hash of both evaluations would be the old client's, and equal).
    "reach narrowed": (
        _edited(replace(kitchen_node(), witness_scope=WitnessScope())),
        ReasonCode.POLICY_CHANGED,
    ),
    "any other edit": (
        _edited(replace(kitchen_node(), limits=ClientLimits(act_per_minute=5))),
        ReasonCode.POLICY_CHANGED,
    ),
}


@pytest.mark.parametrize("kind", [ConfirmationKind.WITNESS, ConfirmationKind.SOFT])
@pytest.mark.parametrize("change", CHANGES)
async def test_red_team_a_client_that_changed_during_the_wait_confirms_nothing(
    change: str, kind: ConfirmationKind
) -> None:
    # The owner deals with a stolen node while the thief walks to the button (or says yes). Drop
    # the second look at the client and this goes red: the blind would open for a key that no
    # longer exists in that form.
    rig = Rig()
    document, reason = CHANGES[change]
    challenge = await open_challenge(rig, kind)
    if kind is ConfirmationKind.SOFT:
        rig.approves(Elm.kitchen_ceiling)
        rig.clients.replace(document)
        outcome = await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES))
    else:
        call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
        await rig.clock.advance(4)
        evidence = rig.press_the_button()
        rig.approves(
            Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
        )
        rig.clients.replace(document)
        await rig.clock.advance(LONG_POLL_S - 4)
        outcome = answered(call)

    envelope = final(outcome)
    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, reason)
    assert "consume" not in rig.journal
    assert rig.journal[-4:] == ["client", "cancel", "audit:challenge/refused", "conclude"]
    assert rig.challenges.pending == {}
    assert rig.runner.executed == []
    assert len(rig.policy.evaluations) == 1
    (refused,) = rig.records(AuditKind.CHALLENGE, AuditEvent.REFUSED)
    assert (refused.reason, refused.challenge_id) == (reason, challenge.challenge_id)


async def test_an_entry_that_was_reloaded_unchanged_confirms_as_usual() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.approves(Elm.kitchen_ceiling)
    rig.clients.replace(_edited(kitchen_node()))

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert envelope.status is EnvelopeStatus.OK


def _other_targets(rig: Rig) -> None:
    rig.approves(Elm.kitchen_ceiling, Elm.hallway_ceiling)


def _another_policy(rig: Rig) -> None:
    rig.approves(Elm.kitchen_ceiling, policy_hash=PolicyHash("policy-hash-2"))


def _another_confirmation(rig: Rig) -> None:
    rig.asks(ConfirmationKind.WITNESS, Elm.kitchen_ceiling)


@pytest.mark.parametrize("decide_again", [_other_targets, _another_policy, _another_confirmation])
async def test_a_second_decision_that_differs_from_the_binding_cancels_the_action(
    decide_again: Callable[[Rig], None],
) -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    decide_again(rig)

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, ReasonCode.POLICY_CHANGED)
    assert rig.runner.executed == []
    assert rig.challenges.pending == {}
    assert rig.journal[-2:] == ["audit:decision", "conclude"]


async def test_a_target_that_vanished_while_waiting_is_a_change_not_a_miss() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.house.replace(_without(elm_snapshot(rig.clock), Elm.kitchen_ceiling))

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert envelope.reason is ReasonCode.POLICY_CHANGED
    assert len(rig.policy.evaluations) == 1
    assert rig.runner.executed == []
    vanished = rig.records(AuditKind.DECISION)[-1]
    assert (vanished.reason, vanished.entity_ids) == (ReasonCode.NO_MATCH, ())
    assert vanished.challenge_id == challenge.challenge_id


async def test_a_target_that_left_the_callers_scope_while_waiting_is_a_change_too() -> None:
    # On a first call "out of scope" reads like "not there", so that nobody can ask what exists.
    # Whoever confirmed held a challenge for this very target: they are told the truth, that it
    # changed, instead of "I couldn't find anything like that". The record keeps the true reason.
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, ReasonCode.POLICY_CHANGED)
    assert rig.runner.executed == []
    confirmed = rig.records(AuditKind.DECISION)[-1]
    assert (confirmed.outcome, confirmed.reason) == (
        DecisionOutcome.REFUSED,
        ReasonCode.OUT_OF_SCOPE,
    )
    assert confirmed.challenge_id == challenge.challenge_id


async def test_a_refusal_of_the_second_evaluation_is_passed_on_and_nothing_runs() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.refuses(ReasonCode.CHALLENGE_MISMATCH, tier=Tier.WITNESS)

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CHALLENGE_MISMATCH,
    )
    assert rig.runner.executed == []

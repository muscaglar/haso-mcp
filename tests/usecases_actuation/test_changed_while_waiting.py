"""What changed while somebody walked to the button: the client, the targets, or the policy.

Any of it cancels the action. The challenge was bound to one client, one set of targets and one
policy, and a confirmation of that says nothing about anything else.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

import pytest

from haso_house.domain.audit import AuditEvent, AuditKind
from haso_house.domain.challenges import LONG_POLL_S, ConfirmationKind
from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.clients import Client, ClientLimits, WitnessScope
from haso_house.domain.confirmation import SoftAnswer
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.ids import HaConnectionId, PolicyHash
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import client_entry, clients_document, voice_client
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, Elm, elm_snapshot, kitchen_node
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


@pytest.mark.parametrize("suspended", [True, False], ids=["suspended", "removed"])
async def test_red_team_a_key_revoked_during_the_wait_confirms_nothing(suspended: bool) -> None:
    # The owner revokes a stolen node while the thief walks to the button. Drop the second look
    # at the client and this test goes red: the blind would open for a key that no longer exists.
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(4)
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )
    rig.clients.replace(_revoked(suspended=suspended))
    await rig.clock.advance(LONG_POLL_S - 4)

    envelope = final(answered(call))
    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CLIENT_SUSPENDED,
    )
    assert rig.journal == [
        "admit:free",
        "observe",
        "retry",
        "wait",
        "client",
        "cancel",
        "audit:challenge/refused",
        "conclude",
    ]
    assert rig.challenges.pending == {}
    assert rig.runner.executed == []
    assert len(rig.policy.evaluations) == 1
    (refused,) = rig.records(AuditKind.CHALLENGE, AuditEvent.REFUSED)
    assert (refused.reason, refused.challenge_id) == (envelope.reason, challenge.challenge_id)


async def test_a_soft_yes_from_a_suspended_client_confirms_nothing_either() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.approves(Elm.kitchen_ceiling)
    rig.clients.replace(_revoked(suspended=True))

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert envelope.reason is ReasonCode.CLIENT_SUSPENDED
    assert "consume" not in rig.journal
    assert rig.runner.executed == []


def _edited(client: Client) -> ClientsDocument:
    """clients.yaml after its owner edited the kitchen node's entry and the server reloaded it."""
    return clients_document(client_entry(client, KITCHEN_NODE_KEY), serial=4)


async def test_red_team_a_reach_narrowed_during_the_wait_confirms_nothing() -> None:
    # The owner cannot find the stolen node's entry fast enough to delete it, so they take the
    # lounge out of what it may reach. The thief presses the button during the long-poll. The
    # entry is not suspended, so that check passes; but this call was authenticated as the OLD
    # client, and deciding again as that client would open the blind with a reach nobody grants
    # any more (the policy hash of both evaluations would be the old client's, and equal).
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(4)
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )
    rig.clients.replace(_edited(replace(kitchen_node(), witness_scope=WitnessScope())))
    await rig.clock.advance(LONG_POLL_S - 4)

    envelope = final(answered(call))
    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, ReasonCode.POLICY_CHANGED)
    assert rig.journal == [
        "admit:free",
        "observe",
        "retry",
        "wait",
        "client",
        "cancel",
        "audit:challenge/refused",
        "conclude",
    ]
    assert rig.challenges.pending == {}
    assert rig.runner.executed == []
    assert len(rig.policy.evaluations) == 1
    (refused,) = rig.records(AuditKind.CHALLENGE, AuditEvent.REFUSED)
    assert (refused.reason, refused.challenge_id) == (envelope.reason, challenge.challenge_id)


async def test_any_edit_of_the_entry_cancels_a_soft_yes_too() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.approves(Elm.kitchen_ceiling)
    slower = replace(kitchen_node(), limits=ClientLimits(act_per_minute=5))
    rig.clients.replace(_edited(slower))

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, YES)))

    assert envelope.reason is ReasonCode.POLICY_CHANGED
    assert "consume" not in rig.journal
    assert rig.runner.executed == []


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

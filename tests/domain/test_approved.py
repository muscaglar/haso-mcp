"""ApprovedAction can only come from a policy engine. Each test goes red if its guard is removed."""

from __future__ import annotations

import copy
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain import (
    ApprovalMinter,
    ApprovalSeal,
    ApprovedAction,
    ChallengeId,
    ClientId,
    DecisionId,
    EntityId,
    EntryPoint,
    EventOrigin,
    Evidence,
    EvidenceKind,
    ForgedApprovalError,
    HouseService,
    PolicyHash,
    SealAlreadyClaimedError,
    ServiceCall,
    SoftConfirmation,
    Tier,
)
from haso_house.testing import (
    KITCHEN_BUTTON,
    Elm,
    actuation_ref,
    approval_authority,
    approved_action,
)

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
LIGHT_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))
BLIND_OPEN = ServiceCall(HouseService.COVER_OPEN, (Elm.lounge_blind,))
EVIDENCE = Evidence(
    kind=EvidenceKind.ENTITY_EDGE,
    client_id=ClientId("kitchen-node"),
    witness=KITCHEN_BUTTON,
    entity_id=Elm.kitchen_button,
    observed_at=NOW,
    origin=EventOrigin.LOCAL,
)
SOFT_YES = SoftConfirmation(ChallengeId("challenge-1"), NOW)


def _fields(seal: ApprovalSeal, **changes: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "decision_id": DecisionId("decision-1"),
        "client_id": ClientId("kitchen-node"),
        "tool": EntryPoint.ACT,
        "tier": Tier.KEY_ALONE,
        "calls": (LIGHT_ON,),
        "ref": actuation_ref("key-1"),
        "policy_hash": PolicyHash("hash-1"),
        "approved_at": NOW,
        "seal": seal,
    }
    return {**fields, **changes}


def test_the_minter_creates_an_action_its_seal_covers() -> None:
    seal, minter = approval_authority()

    action = approved_action(minter, (LIGHT_ON,))

    assert seal.covers(action)
    assert action.entity_ids == (Elm.kitchen_ceiling,)
    assert action.proof is None


def test_constructing_an_approved_action_directly_is_refused() -> None:
    seal, _ = approval_authority()

    with pytest.raises(ForgedApprovalError):
        ApprovedAction(**_fields(seal))  # type: ignore[arg-type]  # deliberately dynamic


def test_a_guessed_permit_is_refused() -> None:
    seal, _ = approval_authority()

    with pytest.raises(ForgedApprovalError):
        ApprovedAction(**_fields(seal), permit=object())  # type: ignore[arg-type]  # as above


def test_dataclasses_replace_cannot_alter_an_approved_action() -> None:
    _, minter = approval_authority()
    action = approved_action(minter, (LIGHT_ON,))

    with pytest.raises(ForgedApprovalError):
        dataclasses.replace(action, tier=Tier.WITNESS)


def test_an_approved_action_is_frozen() -> None:
    _, minter = approval_authority()
    action = approved_action(minter, (LIGHT_ON,))

    with pytest.raises(dataclasses.FrozenInstanceError):
        action.calls = (BLIND_OPEN,)  # type: ignore[misc]  # the assignment is the test


def test_the_minting_right_can_be_claimed_only_once() -> None:
    seal, _ = approval_authority()

    with pytest.raises(SealAlreadyClaimedError):
        seal.claim_minter()


def test_a_minter_cannot_be_constructed_without_its_seal_handing_it_out() -> None:
    with pytest.raises(ForgedApprovalError):
        ApprovalMinter(ApprovalSeal(), object())


def test_a_seal_does_not_cover_an_action_minted_under_another_seal() -> None:
    executor_seal, _ = approval_authority()
    _, rogue_minter = approval_authority()

    assert not executor_seal.covers(approved_action(rogue_minter, (LIGHT_ON,)))


def test_a_shallow_copy_is_the_same_approval_under_the_same_seal() -> None:
    seal, minter = approval_authority()
    action = approved_action(minter, (LIGHT_ON,))

    assert seal.covers(copy.copy(action))
    assert copy.copy(action) == action


def test_there_is_no_approval_for_the_never_tier_even_from_the_minter() -> None:
    _, minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (LIGHT_ON,), tier=Tier.NEVER)


def test_a_witness_action_needs_server_observed_evidence() -> None:
    _, minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS)


def test_a_clients_own_yes_is_never_enough_for_the_witness_tier() -> None:
    _, minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=SOFT_YES)


def test_a_witness_action_with_evidence_is_minted() -> None:
    _, minter = approval_authority()

    action = approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=EVIDENCE)

    assert action.proof is EVIDENCE


def test_evidence_of_another_client_approves_nothing() -> None:
    _, minter = approval_authority()
    theirs = dataclasses.replace(EVIDENCE, client_id=ClientId("lounge-node"))

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=theirs)


def test_remote_origin_evidence_approves_nothing() -> None:
    _, minter = approval_authority()
    forged = dataclasses.replace(EVIDENCE, origin=EventOrigin.REMOTE)

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=forged)


@pytest.mark.parametrize(
    "age", [timedelta(seconds=61), timedelta(days=9000), timedelta(seconds=-1.001)]
)
def test_stale_or_future_evidence_approves_nothing(age: timedelta) -> None:
    _, minter = approval_authority()
    old = dataclasses.replace(EVIDENCE, observed_at=NOW - age)

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=old, approved_at=NOW)


def test_evidence_a_house_clock_dated_one_second_ahead_is_accepted_as_the_ledger_accepts_it() -> (
    None
):
    _, minter = approval_authority()
    ahead = dataclasses.replace(EVIDENCE, observed_at=NOW + timedelta(seconds=1))

    action = approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=ahead, approved_at=NOW)

    assert action.proof == ahead


def test_evidence_from_inside_the_challenge_lifetime_is_fresh_enough() -> None:
    _, minter = approval_authority()
    recent = dataclasses.replace(EVIDENCE, observed_at=NOW - timedelta(seconds=60))

    action = approved_action(
        minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=recent, approved_at=NOW
    )

    assert action.proof is recent


def test_only_run_routine_can_turn_a_script_on() -> None:
    _, minter = approval_authority()
    script = ServiceCall(HouseService.SCRIPT_TURN_ON, (Elm.goodnight,))

    assert approved_action(minter, (script,), tool=EntryPoint.RUN_ROUTINE).calls == (script,)
    for tool in (EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE):
        with pytest.raises(ForgedApprovalError):
            approved_action(minter, (script,), tool=tool)
    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (script,), tool=EntryPoint.ACT, tier=Tier.WITNESS, proof=EVIDENCE)


def test_an_approval_remembers_the_call_that_asked_for_it() -> None:
    _, minter = approval_authority()

    action = approved_action(minter, (LIGHT_ON,), idempotency_key="k-7", request_id="r-7")

    assert action.ref == actuation_ref("k-7", request_id="r-7")


def test_a_soft_confirmation_is_accepted_for_the_key_alone_tier() -> None:
    _, minter = approval_authority()

    assert approved_action(minter, (LIGHT_ON,), proof=SOFT_YES).proof is SOFT_YES


def test_a_key_alone_action_cannot_use_a_witness_only_service() -> None:
    _, minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (BLIND_OPEN,), tier=Tier.KEY_ALONE)


def test_a_key_alone_action_cannot_touch_more_than_six_entities() -> None:
    _, minter = approval_authority()
    seven = tuple(EntityId(f"light.lamp_{number}") for number in range(7))

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (ServiceCall(HouseService.LIGHT_TURN_ON, seven),))


def test_no_action_touches_more_than_twelve_entities() -> None:
    _, minter = approval_authority()
    thirteen = tuple(EntityId(f"light.lamp_{number}") for number in range(13))
    call = ServiceCall(HouseService.LIGHT_TURN_ON, thirteen)

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (call,), tier=Tier.WITNESS, proof=EVIDENCE)


def test_an_action_with_no_calls_is_refused() -> None:
    _, minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, ())


def test_entity_ids_are_distinct_and_sorted_across_calls() -> None:
    _, minter = approval_authority()
    calls = (
        ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.lounge_lamp, Elm.kitchen_ceiling)),
        ServiceCall(HouseService.LIGHT_TURN_OFF, (Elm.kitchen_ceiling,)),
    )

    assert approved_action(minter, calls).entity_ids == (Elm.kitchen_ceiling, Elm.lounge_lamp)

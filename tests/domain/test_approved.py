"""ApprovedAction can only come from a policy engine. Each test goes red if its guard is removed."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain import (
    MAX_CHALLENGE_TTL_S,
    ApprovalMinter,
    ApprovalSeal,
    ApprovedAction,
    ArgsDigest,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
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
from haso_house.ports import ChallengeMismatchError
from haso_house.testing import (
    KITCHEN_BUTTON,
    Elm,
    FakeClock,
    RecordingTelemetry,
    SequentialIdSource,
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


@pytest.mark.parametrize(
    "permit", [{}, {"permit": object()}], ids=["no permit", "a guessed permit"]
)
def test_constructing_an_approved_action_directly_is_refused(permit: dict[str, object]) -> None:
    seal, _ = approval_authority()

    with pytest.raises(ForgedApprovalError):
        ApprovedAction(**_fields(seal), **permit)  # type: ignore[arg-type]  # deliberately dynamic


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


def _lamps(count: int) -> ServiceCall:
    lamps = tuple(EntityId(f"light.lamp_{number}") for number in range(count))
    return ServiceCall(HouseService.LIGHT_TURN_ON, lamps)


_WITNESSED: dict[str, Any] = {"tier": Tier.WITNESS, "proof": EVIDENCE}
_THEIRS = dataclasses.replace(EVIDENCE, client_id=ClientId("lounge-node"))
_REMOTE = dataclasses.replace(EVIDENCE, origin=EventOrigin.REMOTE)

NOT_EVEN_THE_MINTER: dict[str, tuple[tuple[ServiceCall, ...], dict[str, Any]]] = {
    "the never tier": ((LIGHT_ON,), {"tier": Tier.NEVER}),
    "no call at all": ((), {}),
    "a witness action with no evidence": ((BLIND_OPEN,), {"tier": Tier.WITNESS}),
    "a client's own yes for the witness tier": (
        (BLIND_OPEN,),
        {"tier": Tier.WITNESS, "proof": SOFT_YES},
    ),
    "evidence of another client": ((BLIND_OPEN,), {"tier": Tier.WITNESS, "proof": _THEIRS}),
    "evidence of remote origin": ((BLIND_OPEN,), {"tier": Tier.WITNESS, "proof": _REMOTE}),
    "a witness-only service on the key alone": ((BLIND_OPEN,), {"tier": Tier.KEY_ALONE}),
    # The caps in force are the engine's to apply; these are the highest any policy can state.
    "thirty-three entities on the key alone": ((_lamps(33),), {}),
    "sixty-five entities, witnessed": ((_lamps(65),), _WITNESSED),
}


@pytest.mark.parametrize("case", NOT_EVEN_THE_MINTER)
def test_what_not_even_the_minter_can_approve(case: str) -> None:
    calls, how = NOT_EVEN_THE_MINTER[case]
    _, minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        approved_action(minter, calls, **how)


def test_the_widest_sets_each_tier_allows_are_minted() -> None:
    _, minter = approval_authority()

    assert len(approved_action(minter, (_lamps(32),)).entity_ids) == 32
    assert len(approved_action(minter, (_lamps(64),), **_WITNESSED).entity_ids) == 64


def test_a_witness_action_with_evidence_is_minted() -> None:
    _, minter = approval_authority()

    action = approved_action(minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=EVIDENCE)

    assert action.proof is EVIDENCE


@pytest.mark.parametrize(
    ("age_s", "accepted"),
    [
        (-1.001, False),  # dated further ahead of the server's clock than the one second allowed
        (-1.0, True),  # a house clock one second ahead, which the ledger accepts too
        (0.0, True),
        (60.0, True),  # pressed at the mint of the longest challenge, confirmed at its deadline
        (61.0, False),
        (9000 * 86400.0, False),
    ],
)
def test_evidence_counts_from_one_second_ahead_to_one_challenge_lifetime_old(
    age_s: float, accepted: bool
) -> None:
    _, minter = approval_authority()
    press = dataclasses.replace(EVIDENCE, observed_at=NOW - timedelta(seconds=age_s))

    def mint() -> ApprovedAction:
        return approved_action(
            minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=press, approved_at=NOW
        )

    if accepted:
        assert mint().proof == press
    else:
        with pytest.raises(ForgedApprovalError):
            mint()


@pytest.mark.parametrize(
    ("offered_after_s", "house_clock_ahead_s", "confirmed_after_s", "counts"),
    [
        (0.001, 0.0, 59.999, True),  # pressed at once, confirmed as the longest challenge ends
        (59.9, 0.0, 59.95, True),  # pressed and confirmed in the last tenth of a second
        (10.0, -5.0, 59.999, True),  # a house clock that runs behind
        (5.0, 0.999, 5.0, True),  # a house clock that runs ahead, inside the tolerance
        (5.0, 1.001, 5.0, False),  # and outside it
    ],
)
async def test_a_press_the_ledger_consumes_is_a_press_the_minter_accepts(
    offered_after_s: float, house_clock_ahead_s: float, confirmed_after_s: float, counts: bool
) -> None:
    # A spent single-use challenge followed by ForgedApprovalError would be a press nobody can
    # repeat: the two layers share their bounds, and here they meet.
    clock = FakeClock(NOW)
    book = ChallengeBook(
        clock, SequentialIdSource("challenge"), RecordingTelemetry(), ttl_s=MAX_CHALLENGE_TTL_S
    )
    _, minter = approval_authority()
    binding = ChallengeBinding(
        ClientId("kitchen-node"),
        EntryPoint.ACT,
        ArgsDigest("digest-1"),
        ConfirmationKind.WITNESS,
        (Elm.lounge_blind,),
        PolicyHash("hash-1"),
    )
    challenge = book.issue(binding, "Press the confirm button.")
    await clock.advance(offered_after_s)
    dated = clock.now() + timedelta(seconds=house_clock_ahead_s)
    press = dataclasses.replace(EVIDENCE, observed_at=dated)

    assert book.offer(press) is counts
    await clock.advance(confirmed_after_s - offered_after_s)

    def mint(proof: Evidence) -> ApprovedAction:
        return approved_action(
            minter, (BLIND_OPEN,), tier=Tier.WITNESS, proof=proof, approved_at=clock.now()
        )

    if counts:
        proof = book.consume(challenge.challenge_id).proof
        assert isinstance(proof, Evidence)
        assert mint(proof).proof == press
    else:
        with pytest.raises(ChallengeMismatchError):
            book.consume(challenge.challenge_id)
        with pytest.raises(ForgedApprovalError):
            mint(press)


def test_only_run_routine_can_turn_a_script_on() -> None:
    _, minter = approval_authority()
    script = ServiceCall(HouseService.SCRIPT_TURN_ON, (Elm.goodnight,))

    assert approved_action(minter, (script,), tool=EntryPoint.RUN_ROUTINE).calls == (script,)
    for tool in (EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE):
        with pytest.raises(ForgedApprovalError):
            approved_action(minter, (script,), tool=tool)
    with pytest.raises(ForgedApprovalError):
        approved_action(minter, (script,), tool=EntryPoint.ACT, tier=Tier.WITNESS, proof=EVIDENCE)


def test_a_soft_confirmation_is_accepted_for_the_key_alone_tier() -> None:
    _, minter = approval_authority()

    assert approved_action(minter, (LIGHT_ON,), proof=SOFT_YES).proof is SOFT_YES


def test_entity_ids_are_distinct_and_sorted_across_calls() -> None:
    _, minter = approval_authority()
    calls = (
        ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.lounge_lamp, Elm.kitchen_ceiling)),
        ServiceCall(HouseService.LIGHT_TURN_OFF, (Elm.kitchen_ceiling,)),
    )

    assert approved_action(minter, calls).entity_ids == (Elm.kitchen_ceiling, Elm.lounge_lamp)

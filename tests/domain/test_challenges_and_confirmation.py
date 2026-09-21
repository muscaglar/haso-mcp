from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain.challenges import (
    DEFAULT_CHALLENGE_TTL_S,
    LONG_POLL_S,
    MAX_CHALLENGE_ROUNDS,
    MAX_CHALLENGE_TTL_S,
    STATE_SEAL_TTL_S,
    Challenge,
    ChallengeBinding,
    ConfirmationKind,
    ConfirmedChallenge,
)
from haso_house.domain.confirmation import ConfirmationRound, PendingConfirmation, SoftAnswer
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.evidence import SoftConfirmation
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, PolicyHash
from haso_house.domain.reasons import ReasonCode
from haso_house.testing.elm_cottage import Elm

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


def _challenge(kind: ConfirmationKind) -> Challenge:
    binding = ChallengeBinding(
        ClientId("kitchen-node"),
        EntryPoint.ACT,
        ArgsDigest("digest-1"),
        kind,
        (Elm.lounge_blind,),
        PolicyHash("hash-1"),
    )
    return Challenge(
        ChallengeId("challenge-1"), binding, NOW, NOW + timedelta(seconds=45), "Press the button."
    )


def test_the_time_limits_are_the_documented_ones() -> None:
    assert (DEFAULT_CHALLENGE_TTL_S, MAX_CHALLENGE_TTL_S, LONG_POLL_S) == (45.0, 60.0, 10.0)
    assert MAX_CHALLENGE_ROUNDS == 8
    assert STATE_SEAL_TTL_S == 70.0, "one deadline plus one long-poll, not the SDK's ten minutes"


def test_a_confirmed_challenge_carries_the_proof_the_ledger_vouches_for() -> None:
    challenge = _challenge(ConfirmationKind.SOFT)
    yes = SoftConfirmation(challenge.challenge_id, NOW)

    confirmed = ConfirmedChallenge(challenge, yes)

    assert (confirmed.challenge, confirmed.proof, confirmed.rounds) == (challenge, yes, 1)


def test_a_challenge_expires_exactly_at_its_deadline() -> None:
    challenge = _challenge(ConfirmationKind.WITNESS)

    assert not challenge.is_expired(NOW + timedelta(seconds=44.9))
    assert challenge.is_expired(NOW + timedelta(seconds=45))


def test_a_first_call_is_not_a_retry() -> None:
    assert not ConfirmationRound().is_retry
    assert ConfirmationRound().supported
    assert ConfirmationRound(challenge_id=ChallengeId("challenge-1")).is_retry


def test_an_answer_without_a_challenge_is_meaningless() -> None:
    with pytest.raises(InvalidValueError):
        ConfirmationRound(answer=SoftAnswer.ACCEPTED)


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        (ConfirmationKind.SOFT, ReasonCode.SOFT_CONFIRMATION_REQUIRED),
        (ConfirmationKind.WITNESS, ReasonCode.WITNESS_REQUIRED),
    ],
)
def test_a_pending_confirmation_speaks_the_servers_prompt(
    kind: ConfirmationKind, reason: ReasonCode
) -> None:
    pending = PendingConfirmation.of(_challenge(kind), NOW + timedelta(seconds=15))

    assert pending.envelope.status is EnvelopeStatus.NEEDS_CONFIRMATION
    assert pending.envelope.reason is reason
    assert pending.envelope.say == "Press the button."
    assert pending.envelope.detail == {"kind": kind.value, "expires_in_s": 30}


def test_the_time_left_is_never_negative() -> None:
    late = PendingConfirmation.of(_challenge(ConfirmationKind.WITNESS), NOW + timedelta(minutes=5))

    assert late.envelope.detail == {"kind": "witness", "expires_in_s": 0}


def test_a_pending_confirmation_cannot_carry_a_final_envelope() -> None:
    with pytest.raises(InvalidValueError):
        PendingConfirmation(_challenge(ConfirmationKind.WITNESS), ToolEnvelope.ok())


def test_a_pending_confirmation_cannot_name_the_wrong_kind() -> None:
    soft = ToolEnvelope.because(ReasonCode.SOFT_CONFIRMATION_REQUIRED)

    with pytest.raises(InvalidValueError):
        PendingConfirmation(_challenge(ConfirmationKind.WITNESS), soft)

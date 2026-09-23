from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain import (
    ArgsDigest,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    ConfirmationRound,
    EntryPoint,
    InvalidValueError,
    PendingConfirmation,
    PolicyHash,
    ReasonCode,
    SoftAnswer,
    ToolEnvelope,
)
from haso_house.testing import Elm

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


def test_an_answer_without_a_challenge_is_meaningless() -> None:
    with pytest.raises(InvalidValueError):
        ConfirmationRound(answer=SoftAnswer.ACCEPTED)


def test_the_time_left_is_never_negative() -> None:
    late = PendingConfirmation.of(_challenge(ConfirmationKind.WITNESS), NOW + timedelta(minutes=5))

    assert late.envelope.detail == {"kind": "witness", "expires_in_s": 0}


@pytest.mark.parametrize(
    "envelope",
    [ToolEnvelope.ok(), ToolEnvelope.because(ReasonCode.SOFT_CONFIRMATION_REQUIRED)],
    ids=["a final answer", "the question of the other kind"],
)
def test_a_pending_witness_confirmation_carries_only_its_own_question(
    envelope: ToolEnvelope,
) -> None:
    with pytest.raises(InvalidValueError):
        PendingConfirmation(_challenge(ConfirmationKind.WITNESS), envelope)

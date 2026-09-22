from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain import (
    ActionKind,
    ActRequest,
    ArgsDigest,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    ConfirmationRound,
    EntryPoint,
    EnvelopeStatus,
    IdempotencyKey,
    InvalidValueError,
    PendingConfirmation,
    PolicyHash,
    ReasonCode,
    SoftAnswer,
    TargetSelector,
    ToolEnvelope,
)
from haso_house.ports import ChallengeMismatchError
from haso_house.testing import Elm, FakeClock, RecordingTelemetry, SequentialIdSource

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


# ------------------------------------------------------------------------------------------------
# The hand-over to the ledger: a challenge is bound to the DIGEST of the request, and the ids of
# "blind to 10 %" and "blind to 100 %" are the same, so only the digest can tell them apart.
# ------------------------------------------------------------------------------------------------

_BLIND = TargetSelector(entity_ids=(Elm.lounge_blind,))
_KEY = IdempotencyKey("turn-1")
_TO_TEN = ActRequest(ActionKind.SET_POSITION, _BLIND, _KEY, value=10)
_CLOSE = ActRequest(ActionKind.CLOSE, _BLIND, _KEY)


@pytest.mark.parametrize(
    ("asked", "swapped"),
    [
        (_TO_TEN, replace(_TO_TEN, value=100)),
        (_CLOSE, replace(_CLOSE, kind=ActionKind.OPEN)),
        (_CLOSE, replace(_CLOSE, targets=TargetSelector(area="lounge", domain="cover"))),
    ],
    ids=["another number", "another verb", "the same blind, named another way"],
)
def test_a_press_given_for_one_request_cannot_be_spent_on_another(
    asked: ActRequest, swapped: ActRequest
) -> None:
    clock = FakeClock(NOW)
    book = ChallengeBook(clock, SequentialIdSource("challenge"), RecordingTelemetry())
    kitchen = ClientId("kitchen-node")
    binding = ChallengeBinding(
        kitchen,
        EntryPoint.ACT,
        asked.digest,
        ConfirmationKind.WITNESS,
        (Elm.lounge_blind,),
        PolicyHash("hash-1"),
    )
    challenge = book.issue(binding, "Press the confirm button.")

    with pytest.raises(ChallengeMismatchError):
        book.retry(challenge.challenge_id, kitchen, EntryPoint.ACT, swapped.digest)

    # The refusal cost the owner nothing: the request that WAS asked for still goes through,
    # whatever key its retry carries.
    honest = replace(asked, idempotency_key=IdempotencyKey("turn-1-retry"))
    assert book.retry(challenge.challenge_id, kitchen, EntryPoint.ACT, honest.digest) == challenge

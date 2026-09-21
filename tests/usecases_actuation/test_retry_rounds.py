"""A retry is free only while it IS one; declines and waits answer without running anything."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from haso_house.domain.audit import AuditEvent, AuditKind
from haso_house.domain.challenges import LONG_POLL_S, ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound, SoftAnswer
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import ChallengeId
from haso_house.domain.reasons import ReasonCode
from tests.usecases_actuation.rig import (
    BLIND,
    LIGHT,
    Rig,
    answered,
    ctx,
    final,
    open_challenge,
    pending,
    retry_of,
    routine,
)

type Scenario = Callable[[Rig], Awaitable[tuple[ConfirmationRound, ReasonCode]]]
"""Brings a rig to the point where its next retry must be refused, and says with which reason."""


async def test_a_retry_is_admitted_without_being_charged() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)

    await rig.control.act(ctx(), LIGHT, retry_of(challenge))

    assert [charge for _, charge in rig.guard.admitted] == [True, False]
    assert rig.guard.charged == []
    assert rig.journal[0] == "admit:free"


async def test_a_refusal_from_admit_ends_a_retry_too() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.CLIENT_SUSPENDED)

    envelope = await rig.control.act(ctx(), LIGHT, retry_of(challenge, SoftAnswer.ACCEPTED))

    assert envelope is rig.guard.refusal
    assert rig.journal == ["admit:free", "conclude"]
    assert challenge.challenge_id in rig.challenges.pending


async def _stale(rig: Rig) -> tuple[ConfirmationRound, ReasonCode]:
    await open_challenge(rig, ConfirmationKind.SOFT)
    return ConfirmationRound(challenge_id=ChallengeId("never-issued")), ReasonCode.CHALLENGE_UNKNOWN


async def _expired(rig: Rig) -> tuple[ConfirmationRound, ReasonCode]:
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    await rig.clock.advance(46)
    return retry_of(challenge, SoftAnswer.ACCEPTED), ReasonCode.CHALLENGE_EXPIRED


async def _other_arguments(rig: Rig) -> tuple[ConfirmationRound, ReasonCode]:
    # The challenge was issued for the blind; the retry below asks for the kitchen light.
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)
    return retry_of(challenge), ReasonCode.CHALLENGE_MISMATCH


async def _too_many_rounds(rig: Rig) -> tuple[ConfirmationRound, ReasonCode]:
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    for _ in range(8):
        pending(await rig.control.act(ctx(), LIGHT, retry_of(challenge)))
    rig.journal.clear()
    return retry_of(challenge, SoftAnswer.ACCEPTED), ReasonCode.CHALLENGE_ROUNDS_EXCEEDED


@pytest.mark.parametrize("scenario", [_stale, _expired, _other_arguments, _too_many_rounds])
async def test_a_retry_the_ledger_refuses_is_charged_answered_and_audited(
    scenario: Scenario,
) -> None:
    # Remove the charge and this test goes red: a stale state would be a way around the limit.
    rig = Rig()
    round_, reason = await scenario(rig)

    envelope = final(await rig.control.act(ctx(), LIGHT, round_))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, reason)
    assert rig.journal == [
        "admit:free",
        "observe",
        "retry",
        "charge",
        "audit:challenge/refused",
        "conclude",
    ]
    assert len(rig.guard.charged) == 1
    (refused,) = rig.records(AuditKind.CHALLENGE, AuditEvent.REFUSED)
    assert (refused.reason, refused.challenge_id) == (reason, round_.challenge_id)
    assert rig.runner.executed == []
    assert len(rig.policy.evaluations) == 1


async def test_when_the_late_charge_finds_the_bucket_empty_that_is_the_answer() -> None:
    rig = Rig()
    round_, _ = await _stale(rig)
    rig.guard.charge_refusal = ToolEnvelope.because(
        ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0}
    )

    envelope = await rig.control.act(ctx(), LIGHT, round_)

    assert envelope is rig.guard.charge_refusal
    assert rig.journal == ["admit:free", "observe", "retry", "charge", "conclude"]
    # A flood of stale states must not be able to fill the audit trail either.
    assert rig.records(AuditKind.CHALLENGE, AuditEvent.REFUSED) == []


async def test_a_challenge_of_another_tool_is_a_mismatch() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)

    envelope = final(
        await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), retry_of(challenge))
    )

    assert envelope.reason is ReasonCode.CHALLENGE_MISMATCH
    assert len(rig.guard.charged) == 1


async def test_a_soft_decline_cancels_the_challenge_and_is_not_charged() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)

    envelope = final(await rig.control.act(ctx(), LIGHT, retry_of(challenge, SoftAnswer.DECLINED)))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CONFIRMATION_DECLINED,
    )
    assert rig.journal == [
        "admit:free",
        "observe",
        "retry",
        "cancel",
        "audit:challenge/declined",
        "conclude",
    ]
    assert rig.challenges.pending == {}
    assert rig.runner.executed == []
    (declined,) = rig.records(AuditKind.CHALLENGE, AuditEvent.DECLINED)
    assert declined.challenge_id == challenge.challenge_id


async def test_a_soft_retry_without_an_answer_is_still_pending_with_the_time_that_is_left() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.SOFT)
    await rig.clock.advance(5)

    answer = pending(await rig.control.act(ctx(), LIGHT, retry_of(challenge)))

    assert answer.challenge is challenge
    assert answer.envelope.detail == {"kind": "soft", "expires_in_s": 40}
    assert rig.journal == ["admit:free", "observe", "retry", "conclude"]
    assert rig.challenges.waits == []
    assert rig.guard.concluded[-1].envelope is answer.envelope


async def test_a_witness_retry_long_polls_and_is_still_pending_without_evidence() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(LONG_POLL_S - 1)
    assert not call.done()
    await rig.clock.advance(1)

    answer = pending(answered(call))
    assert answer.envelope.reason is ReasonCode.WITNESS_REQUIRED
    assert answer.envelope.detail == {"kind": "witness", "expires_in_s": 35}
    assert rig.challenges.waits == [LONG_POLL_S]
    assert rig.journal == ["admit:free", "observe", "retry", "wait", "conclude"]
    assert rig.guard.charged == []
    assert rig.runner.executed == []


async def test_a_clients_yes_never_confirms_a_witness_challenge() -> None:
    # Nothing the client sends is evidence. Treat its yes as one and the blind would open.
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    call = asyncio.ensure_future(
        rig.control.act(ctx(), BLIND, retry_of(challenge, SoftAnswer.ACCEPTED))
    )
    await rig.clock.advance(LONG_POLL_S)

    pending(answered(call))
    assert "consume" not in rig.journal
    assert rig.runner.executed == []


async def test_a_client_may_call_a_witness_challenge_off() -> None:
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    envelope = final(await rig.control.act(ctx(), BLIND, retry_of(challenge, SoftAnswer.DECLINED)))

    assert envelope.reason is ReasonCode.CONFIRMATION_DECLINED
    assert rig.challenges.pending == {}
    assert rig.challenges.waits == []


async def test_hanging_up_during_the_long_poll_leaves_the_challenge_open_and_nothing_behind() -> (
    None
):
    rig = Rig()
    challenge = await open_challenge(rig, ConfirmationKind.WITNESS)

    call = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(3)
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)

    assert call.cancelled()
    assert rig.clock.sleepers == 0
    assert challenge.challenge_id in rig.challenges.pending
    assert rig.journal == ["admit:free", "observe", "retry", "wait"]

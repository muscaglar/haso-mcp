"""The ledger's promises, held against the double AND the real ChallengeBook so they cannot drift.

ChallengeBook's own tests hold the fine print (telemetry, the monotonic bound, clock tolerance).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Protocol

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain import (
    MAX_CHALLENGE_ROUNDS,
    ArgsDigest,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    EntryPoint,
    EventOrigin,
    Evidence,
    EvidenceKind,
    PolicyHash,
    SoftConfirmation,
    StateChanged,
)
from haso_house.ports import (
    ChallengeExpiredError,
    ChallengeLedger,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    EvidenceInbox,
    WitnessSource,
)
from haso_house.testing import (
    KITCHEN_BUTTON,
    Elm,
    FakeChallengeLedger,
    FakeClock,
    RecordingTelemetry,
    ScriptedWitnessSource,
    SequentialIdSource,
    elm_clients,
    elm_snapshot,
    make_state,
)

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
DIGEST = ArgsDigest("digest-1")


class _Ledger(ChallengeLedger, EvidenceInbox, Protocol):
    """Both sides of a ledger: what a use case sees and what the witness watcher sees."""


def _binding(kind: ConfirmationKind, client_id: ClientId = KITCHEN) -> ChallengeBinding:
    return ChallengeBinding(
        client_id, EntryPoint.ACT, DIGEST, kind, (Elm.lounge_blind,), PolicyHash("hash-1")
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(params=["double", "real"])
def ledger(request: pytest.FixtureRequest, clock: FakeClock) -> _Ledger:
    ids = SequentialIdSource("challenge")
    if request.param == "double":
        return FakeChallengeLedger(clock, ids)
    return ChallengeBook(clock, ids, RecordingTelemetry())


def _press(clock: FakeClock, client_id: ClientId = KITCHEN) -> Evidence:
    return Evidence(
        EvidenceKind.ENTITY_EDGE,
        client_id,
        KITCHEN_BUTTON,
        Elm.kitchen_button,
        clock.now(),
        EventOrigin.LOCAL,
    )


async def test_a_soft_challenge_is_closed_once_with_a_confirmation_the_ledger_stamps(
    ledger: _Ledger, clock: FakeClock
) -> None:
    challenge = ledger.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")
    await clock.advance(3)

    assert ledger.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is challenge
    confirmed = ledger.consume(challenge.challenge_id)

    assert confirmed.challenge is challenge
    assert confirmed.proof == SoftConfirmation(challenge.challenge_id, clock.now())
    assert confirmed.rounds == 1
    with pytest.raises(ChallengeUnknownError):
        ledger.consume(challenge.challenge_id)


async def test_a_witness_challenge_closes_only_on_evidence_the_ledger_accepted(
    ledger: _Ledger, clock: FakeClock
) -> None:
    challenge = ledger.issue(_binding(ConfirmationKind.WITNESS), "Press the button.")

    with pytest.raises(ChallengeMismatchError):
        ledger.consume(challenge.challenge_id)

    await clock.advance(2)
    press = _press(clock)
    assert ledger.offer(press)
    assert await ledger.wait_for_evidence(challenge.challenge_id, 10.0)
    assert ledger.consume(challenge.challenge_id).proof is press


async def test_a_press_outside_the_window_or_for_somebody_else_proves_nothing(
    ledger: _Ledger, clock: FakeClock
) -> None:
    early = _press(clock)
    await clock.advance(1)
    challenge = ledger.issue(_binding(ConfirmationKind.WITNESS), "Press the button.")
    ledger.issue(_binding(ConfirmationKind.SOFT, LOUNGE), "Shall I go ahead?")
    await clock.advance(1)
    in_time = _press(clock)

    assert not ledger.offer(early), "observed before the mint"
    assert not ledger.offer(_press(clock, ClientId("study-node"))), "nobody's challenge"
    assert not ledger.offer(_press(clock, LOUNGE)), "a soft challenge takes no evidence"
    await clock.advance(60)
    assert not ledger.offer(_press(clock)), "observed after the deadline"
    assert not ledger.offer(in_time), "observed in time, handed in after the deadline"
    assert await ledger.wait_for_evidence(challenge.challenge_id, 10.0) is False


async def test_evidence_held_at_the_deadline_confirms_nothing(
    ledger: _Ledger, clock: FakeClock
) -> None:
    challenge = ledger.issue(_binding(ConfirmationKind.WITNESS), "Press the button.")
    await clock.advance(2)
    assert ledger.offer(_press(clock))

    await clock.advance((challenge.deadline - clock.now()).total_seconds())

    assert await ledger.wait_for_evidence(challenge.challenge_id, 10.0) is False


async def test_the_long_poll_runs_on_the_clock_and_never_past_the_deadline(
    ledger: _Ledger, clock: FakeClock
) -> None:
    challenge = ledger.issue(_binding(ConfirmationKind.WITNESS), "Press the button.")
    waiting = asyncio.ensure_future(ledger.wait_for_evidence(challenge.challenge_id, 10.0))

    await clock.advance(9)
    assert not waiting.done()
    await clock.advance(1)
    assert await waiting is False

    await clock.advance(30)
    last = asyncio.ensure_future(ledger.wait_for_evidence(challenge.challenge_id, 10.0))
    await clock.advance(5)
    assert await last is False, "five seconds were left, so it waited five"
    assert await ledger.wait_for_evidence(ChallengeId("never-issued"), 10.0) is False


async def test_the_deadline_is_the_only_authority(ledger: _Ledger, clock: FakeClock) -> None:
    challenge = ledger.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")

    await clock.advance(45)

    with pytest.raises(ChallengeExpiredError):
        ledger.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeUnknownError):
        ledger.consume(challenge.challenge_id)


def test_a_retry_must_fit_the_binding_and_the_rounds_are_capped(ledger: _Ledger) -> None:
    challenge = ledger.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")
    challenge_id = challenge.challenge_id

    for client, tool, digest in (
        (LOUNGE, EntryPoint.ACT, DIGEST),
        (KITCHEN, EntryPoint.RUN_ROUTINE, DIGEST),
        (KITCHEN, EntryPoint.ACT, ArgsDigest("other")),
    ):
        with pytest.raises(ChallengeMismatchError):
            ledger.retry(challenge_id, client, tool, digest)
    for _ in range(MAX_CHALLENGE_ROUNDS):
        ledger.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeRoundsExceededError):
        ledger.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeUnknownError):  # one retry too many closed it for good
        ledger.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


def test_a_new_request_supersedes_the_clients_pending_challenge_and_nobody_elses(
    ledger: _Ledger,
) -> None:
    first = ledger.issue(_binding(ConfirmationKind.SOFT), "First?")
    other = ledger.issue(_binding(ConfirmationKind.SOFT, LOUNGE), "Theirs?")

    second = ledger.issue(_binding(ConfirmationKind.WITNESS), "Second?")

    with pytest.raises(ChallengeUnknownError):
        ledger.retry(first.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    assert ledger.retry(second.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is second
    ledger.cancel(first.challenge_id)
    ledger.cancel(second.challenge_id)
    with pytest.raises(ChallengeUnknownError):
        ledger.retry(second.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    assert ledger.retry(other.challenge_id, LOUNGE, EntryPoint.ACT, DIGEST) is other


async def test_the_double_shows_what_is_pending_and_how_long_each_wait_was() -> None:
    double = FakeChallengeLedger(FakeClock(), SequentialIdSource("challenge"))
    challenge = double.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")

    assert set(double.pending) == {challenge.challenge_id}
    assert await double.wait_for_evidence(ChallengeId("never-issued"), 10.0) is False
    double.cancel(challenge.challenge_id)

    assert (double.pending, double.waits) == ({}, [10.0])


async def test_the_scripted_witness_source_answers_in_order_then_with_nothing() -> None:
    clock = FakeClock()
    press = _press(clock)
    source = ScriptedWitnessSource(press, None)
    port: WitnessSource = source
    before = make_state(Elm.kitchen_button, "off")
    event = StateChanged(
        Elm.kitchen_button, before, replace(before, state="on"), clock.now(), EventOrigin.LOCAL
    )
    clients = [entry.client for entry in elm_clients().entries]

    answers = [await port.examine(event, clients, elm_snapshot(clock)) for _ in range(3)]

    assert answers == [press, None, None]
    assert port.kind is EvidenceKind.ENTITY_EDGE
    assert source.examined == [event] * 3

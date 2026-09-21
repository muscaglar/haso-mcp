"""The ledger double keeps the ports' promises; ChallengeBook's own tests hold the fine print."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from haso_house.domain.challenges import (
    MAX_CHALLENGE_ROUNDS,
    ChallengeBinding,
    ConfirmationKind,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import EventOrigin, Evidence, EvidenceKind, SoftConfirmation
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, PolicyHash
from haso_house.ports.challenges import (
    ChallengeExpiredError,
    ChallengeLedger,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    EvidenceInbox,
)
from haso_house.ports.witness import WitnessSource
from haso_house.testing.builders import make_state
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, Elm, elm_clients, elm_snapshot
from haso_house.testing.fake_challenge_ledger import FakeChallengeLedger, ScriptedWitnessSource
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource

KITCHEN = ClientId("kitchen-node")
DIGEST = ArgsDigest("digest-1")


def _binding(kind: ConfirmationKind, client_id: ClientId = KITCHEN) -> ChallengeBinding:
    return ChallengeBinding(
        client_id, EntryPoint.ACT, DIGEST, kind, (Elm.lounge_blind,), PolicyHash("hash-1")
    )


def _ledger() -> tuple[FakeChallengeLedger, FakeClock]:
    clock = FakeClock()
    return FakeChallengeLedger(clock, SequentialIdSource("challenge")), clock


def _press(clock: FakeClock, client_id: ClientId = KITCHEN) -> Evidence:
    return Evidence(
        EvidenceKind.ENTITY_EDGE,
        client_id,
        KITCHEN_BUTTON,
        Elm.kitchen_button,
        clock.now(),
        EventOrigin.LOCAL,
    )


def test_it_fits_both_ports() -> None:
    ledger, _ = _ledger()
    for_use_cases: ChallengeLedger = ledger
    for_the_watcher: EvidenceInbox = ledger

    assert for_use_cases is for_the_watcher


async def test_a_soft_challenge_is_closed_once_with_a_confirmation_the_ledger_stamps() -> None:
    ledger, clock = _ledger()
    challenge = ledger.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")
    await clock.advance(3)

    assert ledger.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is challenge
    confirmed = ledger.consume(challenge.challenge_id)

    assert confirmed.challenge is challenge
    assert confirmed.proof == SoftConfirmation(challenge.challenge_id, clock.now())
    assert confirmed.rounds == 1
    with pytest.raises(ChallengeUnknownError):
        ledger.consume(challenge.challenge_id)


async def test_a_witness_challenge_closes_only_on_evidence_the_ledger_accepted() -> None:
    ledger, clock = _ledger()
    challenge = ledger.issue(_binding(ConfirmationKind.WITNESS), "Press the button.")

    with pytest.raises(ChallengeMismatchError):
        ledger.consume(challenge.challenge_id)

    await clock.advance(2)
    press = _press(clock)
    assert ledger.offer(press)
    assert await ledger.wait_for_evidence(challenge.challenge_id, 10.0)
    assert ledger.consume(challenge.challenge_id).proof is press


async def test_a_press_before_the_request_or_for_somebody_else_proves_nothing() -> None:
    ledger, clock = _ledger()
    early = _press(clock)
    await clock.advance(1)
    ledger.issue(_binding(ConfirmationKind.WITNESS), "Press the button.")
    soft, _ = _ledger()
    soft.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")
    await clock.advance(1)

    assert not ledger.offer(early), "observed before the mint"
    assert not ledger.offer(_press(clock, ClientId("lounge-node"))), "another client's button"
    assert not soft.offer(replace(_press(clock), observed_at=early.observed_at + timedelta(1)))
    await clock.advance(60)
    assert not ledger.offer(_press(clock)), "observed after the deadline"


async def test_the_long_poll_runs_on_the_clock_and_never_past_the_deadline() -> None:
    ledger, clock = _ledger()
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
    assert ledger.waits == [10.0, 10.0]
    assert await ledger.wait_for_evidence(ChallengeId("never-issued"), 10.0) is False


async def test_the_deadline_is_the_only_authority() -> None:
    ledger, clock = _ledger()
    challenge = ledger.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")

    await clock.advance(45)

    with pytest.raises(ChallengeExpiredError):
        ledger.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeUnknownError):
        ledger.consume(challenge.challenge_id)


def test_a_retry_must_fit_the_binding_and_the_rounds_are_capped() -> None:
    ledger, _ = _ledger()
    challenge = ledger.issue(_binding(ConfirmationKind.SOFT), "Shall I go ahead?")
    challenge_id = challenge.challenge_id

    for client, tool, digest in (
        (ClientId("lounge-node"), EntryPoint.ACT, DIGEST),
        (KITCHEN, EntryPoint.RUN_ROUTINE, DIGEST),
        (KITCHEN, EntryPoint.ACT, ArgsDigest("other")),
    ):
        with pytest.raises(ChallengeMismatchError):
            ledger.retry(challenge_id, client, tool, digest)
    for _ in range(MAX_CHALLENGE_ROUNDS):
        ledger.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeRoundsExceededError):
        ledger.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    assert challenge_id not in ledger.pending


def test_a_new_request_supersedes_the_clients_pending_challenge_and_nobody_elses() -> None:
    ledger, _ = _ledger()
    first = ledger.issue(_binding(ConfirmationKind.SOFT), "First?")
    other = ledger.issue(_binding(ConfirmationKind.SOFT, ClientId("lounge-node")), "Theirs?")

    second = ledger.issue(_binding(ConfirmationKind.WITNESS), "Second?")

    assert set(ledger.pending) == {other.challenge_id, second.challenge_id}
    ledger.cancel(first.challenge_id)
    ledger.cancel(second.challenge_id)
    assert set(ledger.pending) == {other.challenge_id}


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

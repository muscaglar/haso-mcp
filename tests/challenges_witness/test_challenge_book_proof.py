"""The ledger is the only source of a proof, and a press outside the window proves nothing."""

from __future__ import annotations

import inspect
from datetime import timedelta

import pytest

from haso_house.challenges import EVIDENCE_CLOCK_TOLERANCE_S, ChallengeBook
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.evidence import Evidence, SoftConfirmation
from haso_house.ports.challenges import ChallengeLedger, ChallengeMismatchError
from haso_house.ports.telemetry_labels import EvidenceVerdict
from haso_house.ports.telemetry_metrics import MetricName
from tests.challenges_witness.stage import (
    KITCHEN,
    LOUNGE,
    PROMPT,
    Desk,
    binding,
    open_book,
    press_seen,
)

SOFT = ConfirmationKind.SOFT
WITNESS = ConfirmationKind.WITNESS


def _verdicts(desk: Desk, verdict: EvidenceVerdict) -> float:
    return desk.telemetry.total(MetricName.WITNESS_EVIDENCE, verdict=verdict)


def test_consume_takes_no_proof_from_its_caller() -> None:
    for consume in (ChallengeBook.consume, ChallengeLedger.consume):
        assert list(inspect.signature(consume).parameters) == ["self", "challenge_id"]


async def test_a_witness_challenge_without_accepted_evidence_does_not_close() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)

    with pytest.raises(ChallengeMismatchError):
        desk.book.consume(challenge.challenge_id)

    await desk.clock.advance(2)
    press = press_seen(desk.clock.now())
    assert desk.book.offer(press), "the refusal left the challenge open"
    assert desk.book.consume(challenge.challenge_id).proof is press


async def test_a_witness_challenge_hands_back_exactly_the_evidence_the_book_accepted() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(3)
    press = press_seen(desk.clock.now())

    assert desk.book.offer(press)
    confirmed = desk.book.consume(challenge.challenge_id)

    assert confirmed.proof is press
    assert confirmed.challenge is challenge


async def test_a_soft_challenge_is_stamped_with_the_books_own_clock() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(SOFT), PROMPT)
    await desk.clock.advance(7)

    confirmed = desk.book.consume(challenge.challenge_id)

    assert confirmed.proof == SoftConfirmation(challenge.challenge_id, desk.clock.now())


async def test_the_freshest_press_inside_the_window_is_the_one_handed_on() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(3)
    earlier = press_seen(desk.clock.now())
    await desk.clock.advance(15)
    later = press_seen(desk.clock.now())

    assert desk.book.offer(earlier)
    assert desk.book.offer(later)

    assert desk.book.consume(challenge.challenge_id).proof is later


async def test_a_press_before_the_request_proves_nothing() -> None:
    desk = open_book()
    before_the_request = press_seen(desk.clock.now())
    await desk.clock.advance(5)
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    at_the_mint = press_seen(challenge.minted_at)
    await desk.clock.advance(5)

    assert not desk.book.offer(before_the_request)
    assert not desk.book.offer(at_the_mint), "the mint is strictly before the press, or it is not"

    assert _verdicts(desk, EvidenceVerdict.OUTSIDE_WINDOW) == 2
    with pytest.raises(ChallengeMismatchError):
        desk.book.consume(challenge.challenge_id)


async def test_a_press_before_the_request_stamped_by_a_clock_that_runs_ahead_proves_nothing() -> (
    None
):
    desk = open_book()
    five_seconds_fast = timedelta(seconds=5)
    stamped = desk.clock.now() + five_seconds_fast
    await desk.clock.advance(2)
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(0.5)
    press = press_seen(stamped)
    assert challenge.minted_at < press.observed_at < challenge.deadline, "it LOOKS in time"

    assert not desk.book.offer(press), "it is dated in the book's future, so its date is wrong"

    assert _verdicts(desk, EvidenceVerdict.OUTSIDE_WINDOW) == 1
    with pytest.raises(ChallengeMismatchError):
        desk.book.consume(challenge.challenge_id)


async def test_a_press_is_in_the_future_once_it_is_dated_more_than_a_second_ahead() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(3)
    tolerance = timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)
    nearly_in_step = press_seen(desk.clock.now() + timedelta(seconds=0.5))

    assert not desk.book.offer(press_seen(desk.clock.now() + timedelta(seconds=1.5)))
    assert not desk.book.offer(press_seen(desk.clock.now() + tolerance))
    assert desk.book.offer(nearly_in_step), "two hosts kept in step by NTP still work"

    assert _verdicts(desk, EvidenceVerdict.OUTSIDE_WINDOW) == 2
    assert desk.book.consume(challenge.challenge_id).proof is nearly_in_step


async def test_a_press_at_or_after_the_deadline_proves_nothing() -> None:
    desk = open_book(ttl_s=45)
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(44.5)
    a_moment = timedelta(seconds=0.25)

    assert not desk.book.offer(press_seen(challenge.deadline)), "in step with the clock, but late"
    assert not desk.book.offer(press_seen(challenge.deadline + a_moment))

    assert _verdicts(desk, EvidenceVerdict.OUTSIDE_WINDOW) == 2
    with pytest.raises(ChallengeMismatchError):
        desk.book.consume(challenge.challenge_id)


async def test_a_press_made_in_time_but_handed_in_after_the_deadline_proves_nothing() -> None:
    desk = open_book(ttl_s=45)
    desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(44)
    in_time = press_seen(desk.clock.now())
    await desk.clock.advance(1)

    assert not desk.book.offer(in_time), "the book's clock says the deadline has passed"

    assert _verdicts(desk, EvidenceVerdict.OUTSIDE_WINDOW) == 1


async def test_a_press_for_a_client_with_nothing_pending_is_refused() -> None:
    desk = open_book()
    theirs = desk.book.issue(binding(WITNESS, LOUNGE), PROMPT)
    await desk.clock.advance(3)

    assert not desk.book.offer(press_seen(desk.clock.now(), KITCHEN))

    assert _verdicts(desk, EvidenceVerdict.NO_PENDING_CHALLENGE) == 1
    with pytest.raises(ChallengeMismatchError):
        desk.book.consume(theirs.challenge_id)


async def test_a_soft_challenge_never_takes_evidence() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(SOFT), PROMPT)
    await desk.clock.advance(3)

    assert not desk.book.offer(press_seen(desk.clock.now()))

    assert _verdicts(desk, EvidenceVerdict.NO_PENDING_CHALLENGE) == 1
    assert not isinstance(desk.book.consume(challenge.challenge_id).proof, Evidence)


async def test_evidence_belongs_to_its_challenge_and_not_to_the_clients_next_one() -> None:
    desk = open_book()
    desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(3)
    assert desk.book.offer(press_seen(desk.clock.now()))

    next_request = desk.book.issue(binding(WITNESS), PROMPT)

    with pytest.raises(ChallengeMismatchError):
        desk.book.consume(next_request.challenge_id)
    assert not desk.book.offer(press_seen(next_request.minted_at)), "that press came before it"

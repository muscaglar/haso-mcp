"""The ledger's rules (allow-list, single use, one per client), and that it alone holds a proof."""

from __future__ import annotations

import inspect
import math
from datetime import timedelta

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain import (
    EVIDENCE_CLOCK_TOLERANCE_S,
    MAX_CHALLENGE_ROUNDS,
    MAX_CHALLENGE_TTL_S,
    ArgsDigest,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    EntryPoint,
    Evidence,
    InvalidValueError,
    SoftConfirmation,
)
from haso_house.ports import (
    ChallengeExpiredError,
    ChallengeLedger,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    EvidenceInbox,
    EvidenceVerdict,
    MetricName,
)
from haso_house.testing import FakeClock, RecordingTelemetry, SequentialIdSource
from tests.challenges_witness.rig import (
    DIGEST,
    KITCHEN,
    LOUNGE,
    PROMPT,
    Desk,
    binding,
    open_book,
    press_seen,
)

# ------------------------------------------------------------------------------------------------
# The ledger's rules: an allow-list, single use, one per client, a deadline nobody can extend.
# ------------------------------------------------------------------------------------------------

SOFT = ConfirmationKind.SOFT
WITNESS = ConfirmationKind.WITNESS
NEVER_ISSUED = ChallengeId("challenge-never-issued")


def test_the_book_fits_both_of_its_ports() -> None:
    book = open_book().book
    for_use_cases: ChallengeLedger = book
    for_the_watcher: EvidenceInbox = book

    assert for_use_cases is for_the_watcher


def test_a_challenge_carries_its_binding_a_fresh_id_and_the_books_own_deadline() -> None:
    desk = open_book(ttl_s=30)

    challenge = desk.book.issue(binding(WITNESS), PROMPT)

    assert challenge.challenge_id == "challenge-1"
    assert challenge.binding == binding(WITNESS)
    assert challenge.prompt == PROMPT
    assert challenge.minted_at == desk.clock.now()
    assert challenge.deadline == desk.clock.now() + timedelta(seconds=30)


def test_a_book_built_with_no_limits_of_its_own_gives_45_seconds_and_eight_retries() -> None:
    as_deployed = ChallengeBook(FakeClock(), SequentialIdSource(), RecordingTelemetry())

    challenge = as_deployed.issue(binding(SOFT), PROMPT)

    assert challenge.deadline - challenge.minted_at == timedelta(seconds=45)
    for _ in range(8):
        as_deployed.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeRoundsExceededError):
        as_deployed.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


def test_a_challenge_is_single_use() -> None:
    book = open_book().book
    challenge_id = book.issue(binding(SOFT), PROMPT).challenge_id

    book.consume(challenge_id)

    with pytest.raises(ChallengeUnknownError):
        book.consume(challenge_id)
    with pytest.raises(ChallengeUnknownError):
        book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


def test_an_id_the_book_never_issued_is_refused_as_unknown() -> None:
    book = open_book().book
    book.issue(binding(SOFT), PROMPT)

    with pytest.raises(ChallengeUnknownError):
        book.retry(NEVER_ISSUED, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeUnknownError):
        book.consume(NEVER_ISSUED)
    book.cancel(NEVER_ISSUED)


def test_cancelled_and_superseded_ids_are_unknown_from_then_on() -> None:
    book = open_book().book
    cancelled = book.issue(binding(SOFT), PROMPT).challenge_id
    book.cancel(cancelled)
    superseded = book.issue(binding(SOFT), PROMPT).challenge_id
    book.issue(binding(SOFT), PROMPT)

    for gone in (cancelled, superseded):
        with pytest.raises(ChallengeUnknownError):
            book.retry(gone, KITCHEN, EntryPoint.ACT, DIGEST)
        with pytest.raises(ChallengeUnknownError):
            book.consume(gone)


async def test_at_exactly_the_deadline_a_retry_is_refused_as_expired() -> None:
    desk = open_book(ttl_s=45)
    challenge = desk.book.issue(binding(SOFT), PROMPT)

    await desk.clock.advance(45)

    assert desk.clock.now() == challenge.deadline
    with pytest.raises(ChallengeExpiredError):
        desk.book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


async def test_at_exactly_the_deadline_consuming_is_refused_as_expired() -> None:
    desk = open_book(ttl_s=45)
    challenge = desk.book.issue(binding(SOFT), PROMPT)

    await desk.clock.advance(45)

    with pytest.raises(ChallengeExpiredError):
        desk.book.consume(challenge.challenge_id)


async def test_the_last_second_before_the_deadline_still_counts() -> None:
    desk = open_book(ttl_s=45)
    challenge = desk.book.issue(binding(SOFT), PROMPT)

    await desk.clock.advance(44)

    assert desk.book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is challenge
    assert desk.book.consume(challenge.challenge_id).challenge is challenge


async def test_an_expired_challenge_is_dropped_so_the_next_retry_finds_nothing() -> None:
    desk = open_book()
    challenge_id = desk.book.issue(binding(SOFT), PROMPT).challenge_id
    await desk.clock.advance(60)

    with pytest.raises(ChallengeExpiredError):
        desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    with pytest.raises(ChallengeUnknownError):
        desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


@pytest.mark.parametrize(
    "ttl_s", [MAX_CHALLENGE_TTL_S + 0.001, 600.0, 0.0, -1.0, math.inf, math.nan]
)
def test_a_time_limit_above_the_maximum_or_not_positive_is_rejected_at_construction(
    ttl_s: float,
) -> None:
    with pytest.raises(InvalidValueError):
        ChallengeBook(FakeClock(), SequentialIdSource(), RecordingTelemetry(), ttl_s=ttl_s)


def test_the_maximum_time_limit_itself_is_accepted() -> None:
    desk = open_book(ttl_s=MAX_CHALLENGE_TTL_S)

    challenge = desk.book.issue(binding(SOFT), PROMPT)

    assert challenge.deadline - challenge.minted_at == timedelta(seconds=MAX_CHALLENGE_TTL_S)


@pytest.mark.parametrize("max_rounds", [0, -1, MAX_CHALLENGE_ROUNDS + 1])
def test_a_round_limit_outside_the_contract_is_rejected_at_construction(max_rounds: int) -> None:
    with pytest.raises(InvalidValueError):
        open_book(max_rounds=max_rounds)


def test_a_second_request_supersedes_the_clients_first_and_nobody_elses() -> None:
    book = open_book().book
    first = book.issue(binding(SOFT), PROMPT)
    theirs = book.issue(binding(SOFT, LOUNGE), PROMPT)

    second = book.issue(binding(WITNESS), PROMPT)

    with pytest.raises(ChallengeUnknownError):
        book.retry(first.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    assert book.retry(second.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is second
    assert book.retry(theirs.challenge_id, LOUNGE, EntryPoint.ACT, DIGEST) is theirs
    assert book.consume(theirs.challenge_id).challenge is theirs


@pytest.mark.parametrize(
    ("client_id", "tool", "digest"),
    [
        pytest.param(LOUNGE, EntryPoint.ACT, DIGEST, id="another-client"),
        pytest.param(KITCHEN, EntryPoint.RUN_ROUTINE, DIGEST, id="another-tool"),
        pytest.param(KITCHEN, EntryPoint.ACT, ArgsDigest("digest-2"), id="other-arguments"),
    ],
)
def test_a_retry_that_does_not_fit_the_binding_is_refused_and_costs_the_owner_nothing(
    client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
) -> None:
    book = open_book().book
    challenge = book.issue(binding(SOFT), PROMPT)

    with pytest.raises(ChallengeMismatchError):
        book.retry(challenge.challenge_id, client_id, tool, digest)

    assert book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is challenge
    assert book.consume(challenge.challenge_id).rounds == 1, "the stranger's try was no round"


def test_the_ninth_retry_is_refused_and_drops_the_challenge() -> None:
    book = open_book().book
    challenge_id = book.issue(binding(SOFT), PROMPT).challenge_id
    for _ in range(MAX_CHALLENGE_ROUNDS):
        book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    with pytest.raises(ChallengeRoundsExceededError):
        book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    with pytest.raises(ChallengeUnknownError):
        book.consume(challenge_id)


def test_the_rounds_a_confirmation_took_are_handed_on() -> None:
    book = open_book().book
    challenge_id = book.issue(binding(SOFT), PROMPT).challenge_id
    for _ in range(3):
        book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    assert book.consume(challenge_id).rounds == 3


# ------------------------------------------------------------------------------------------------
# The ledger is the only source of a proof, and a press outside the window proves nothing.
# ------------------------------------------------------------------------------------------------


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

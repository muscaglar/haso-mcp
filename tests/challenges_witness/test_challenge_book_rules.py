"""The ledger's rules: an allow-list, single use, one per client, a deadline nobody can extend."""

from __future__ import annotations

import math
from datetime import timedelta

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain.challenges import (
    MAX_CHALLENGE_ROUNDS,
    MAX_CHALLENGE_TTL_S,
    ConfirmationKind,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId
from haso_house.ports.challenges import (
    ChallengeExpiredError,
    ChallengeLedger,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    EvidenceInbox,
)
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.challenges_witness.stage import DIGEST, KITCHEN, LOUNGE, PROMPT, binding, open_book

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

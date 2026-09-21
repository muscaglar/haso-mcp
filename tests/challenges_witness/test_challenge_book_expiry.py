"""How a challenge ends when nobody confirms: logged once, promptly, and answered "expired".

The book has no timer of its own. It notices a passed deadline whenever anything calls it, and
at the end of a long-poll that ran into one, and keeps the dead challenge until its client's
late retry so that the retry hears "expired" rather than "unknown".
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import ChallengeId
from haso_house.ports.challenges import ChallengeExpiredError, ChallengeUnknownError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import ChallengeEvent, EvidenceVerdict
from haso_house.ports.telemetry_metrics import MetricName
from tests.challenges_witness.stage import (
    DIGEST,
    KITCHEN,
    LOUNGE,
    PROMPT,
    Desk,
    binding,
    finished,
    open_book,
    press_seen,
)

SOFT = ConfirmationKind.SOFT
WITNESS = ConfirmationKind.WITNESS
NEVER_ISSUED = ChallengeId("challenge-never-issued")


def _expiries(desk: Desk) -> list[dict[str, object]]:
    lines = desk.telemetry.events_named(LogEvent.CHALLENGE_EXPIRED)
    counted = desk.telemetry.total(MetricName.CHALLENGES, event=ChallengeEvent.EXPIRED)
    assert counted == len(lines), "every expiry line has its count, and the other way round"
    return [dict(line.fields) for line in lines]


def _counted(desk: Desk, event: ChallengeEvent) -> float:
    return desk.telemetry.total(MetricName.CHALLENGES, event=event)


def _another_mint(desk: Desk) -> None:
    desk.book.issue(binding(SOFT, LOUNGE), PROMPT)


def _a_press(desk: Desk) -> None:
    desk.book.offer(press_seen(desk.clock.now()))


def _a_cancel(desk: Desk) -> None:
    desk.book.cancel(NEVER_ISSUED)


def _a_stray_retry(desk: Desk) -> None:
    with pytest.raises(ChallengeUnknownError):
        desk.book.retry(NEVER_ISSUED, LOUNGE, EntryPoint.ACT, DIGEST)


@pytest.mark.parametrize("the_next_call", [_another_mint, _a_press, _a_cancel, _a_stray_retry])
async def test_an_abandoned_challenge_is_logged_as_expired_by_whatever_the_book_does_next(
    the_next_call: Callable[[Desk], object],
) -> None:
    desk = open_book()
    desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(5 * 3600)
    assert not _expiries(desk), "nothing has called the book since, so it has not looked"

    the_next_call(desk)

    assert _expiries(desk) == [{"kind": WITNESS, "rounds": 0}]


async def test_a_long_poll_that_runs_into_the_deadline_logs_the_expiry_there_and_then() -> None:
    desk = open_book(ttl_s=45)
    challenge_id = desk.book.issue(binding(WITNESS), PROMPT).challenge_id
    desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    await desk.clock.advance(40)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge_id, 10.0))
    await desk.clock.advance(4)
    assert not _expiries(desk)

    await desk.clock.advance(1)

    assert await finished(waiting) is False
    assert _expiries(desk) == [{"kind": WITNESS, "rounds": 1}]


async def test_an_expiry_is_logged_once_however_often_the_book_looks() -> None:
    desk = open_book()
    challenge_id = desk.book.issue(binding(WITNESS), PROMPT).challenge_id
    desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    await desk.clock.advance(45)

    assert await desk.book.wait_for_evidence(challenge_id, 10.0) is False
    desk.book.offer(press_seen(desk.clock.now()))
    desk.book.issue(binding(SOFT, LOUNGE), PROMPT)
    for refusal in (ChallengeExpiredError, ChallengeUnknownError):
        with pytest.raises(refusal):
            desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    assert _expiries(desk) == [{"kind": WITNESS, "rounds": 1}]
    assert _counted(desk, ChallengeEvent.REFUSED) == 2, "and each late retry is a refusal"


async def test_a_late_retry_is_told_expired_even_after_the_book_has_noticed_the_expiry() -> None:
    desk = open_book()
    challenge_id = desk.book.issue(binding(WITNESS), PROMPT).challenge_id
    await desk.clock.advance(46)
    desk.book.offer(press_seen(desk.clock.now()))
    desk.book.issue(binding(SOFT, LOUNGE), PROMPT)
    assert len(_expiries(desk)) == 1, "a press that came too late and another mint: both looked"

    with pytest.raises(ChallengeExpiredError):
        desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    with pytest.raises(ChallengeUnknownError):
        desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


async def test_a_challenge_its_clients_next_request_finds_expired_is_not_superseded() -> None:
    desk = open_book()
    expired = desk.book.issue(binding(WITNESS), PROMPT).challenge_id
    await desk.clock.advance(60)

    desk.book.issue(binding(WITNESS), PROMPT)

    assert _expiries(desk) == [{"kind": WITNESS, "rounds": 0}]
    assert _counted(desk, ChallengeEvent.SUPERSEDED) == 0
    assert not desk.telemetry.events_named(LogEvent.CHALLENGE_SUPERSEDED)
    with pytest.raises(ChallengeUnknownError):
        desk.book.retry(expired, KITCHEN, EntryPoint.ACT, DIGEST)


async def test_cancelling_a_challenge_that_had_expired_is_no_decline() -> None:
    desk = open_book()
    challenge_id = desk.book.issue(binding(SOFT), PROMPT).challenge_id
    await desk.clock.advance(45)

    desk.book.cancel(challenge_id)

    assert _expiries(desk) == [{"kind": SOFT, "rounds": 0}]
    assert _counted(desk, ChallengeEvent.DECLINED) == 0, "nobody said no: the time ran out"
    assert not desk.telemetry.events_named(LogEvent.CHALLENGE_DECLINED)
    with pytest.raises(ChallengeUnknownError):
        desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


async def test_an_expired_challenge_that_lingers_can_do_nothing_any_more() -> None:
    desk = open_book(ttl_s=45)
    challenge_id = desk.book.issue(binding(WITNESS), PROMPT).challenge_id
    await desk.clock.advance(2)
    assert desk.book.offer(press_seen(desk.clock.now())), "confirmed in time, but never collected"
    await desk.clock.advance(43)
    desk.book.cancel(NEVER_ISSUED)
    assert len(_expiries(desk)) == 1, "the book has noticed, and keeps it for the late retry"

    assert not desk.book.offer(press_seen(desk.clock.now()))
    assert await desk.book.wait_for_evidence(challenge_id, 10.0) is False
    with pytest.raises(ChallengeExpiredError):
        desk.book.consume(challenge_id)

    rejected = desk.telemetry.total(
        MetricName.WITNESS_EVIDENCE, verdict=EvidenceVerdict.OUTSIDE_WINDOW
    )
    assert rejected == 1

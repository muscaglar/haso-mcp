"""The deadline: how a challenge expires, a stepped clock that cannot stretch it, the long-poll."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from haso_house.domain import ChallengeId, ConfirmationKind, EntryPoint
from haso_house.ports import (
    ChallengeEvent,
    ChallengeExpiredError,
    ChallengeUnknownError,
    EvidenceVerdict,
    LogEvent,
    MetricName,
    SpanName,
    WaitOutcome,
)
from tests.challenges_witness.rig import (
    DIGEST,
    KITCHEN,
    LOUNGE,
    PROMPT,
    Desk,
    SteppedClock,
    answer_at_once,
    binding,
    finished,
    open_book,
    press_seen,
)

# ------------------------------------------------------------------------------------------------
# How a challenge ends when nobody confirms: logged once, promptly, and answered "expired".
#
# The book has no timer of its own. It notices a passed deadline whenever anything calls it, and
# at the end of a long-poll that ran into one, and keeps the dead challenge until its client's
# late retry so that the retry hears "expired" rather than "unknown".
# ------------------------------------------------------------------------------------------------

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

    assert await answer_at_once(desk.book, desk.clock, challenge_id) is False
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
    assert await answer_at_once(desk.book, desk.clock, challenge_id) is False
    with pytest.raises(ChallengeExpiredError):
        desk.book.consume(challenge_id)

    rejected = desk.telemetry.total(
        MetricName.WITNESS_EVIDENCE, verdict=EvidenceVerdict.OUTSIDE_WINDOW
    )
    assert rejected == 1


# ------------------------------------------------------------------------------------------------
# A stepped wall clock cannot stretch a deadline.
#
# A host with no real-time clock starts with the wrong time and has it corrected by NTP in one
# step, in either direction. The contract says a challenge lives "never more than 60 seconds":
# the book therefore also counts the time on the monotonic clock, which no step touches.
# ------------------------------------------------------------------------------------------------

AN_HOUR = 3600.0


def _stepped_desk() -> tuple[Desk, SteppedClock]:
    """A challenge book (45 s to confirm) and its clock, whose wall time can be stepped."""
    clock = SteppedClock()
    return open_book(ttl_s=45, clock=clock), clock


async def test_a_wall_clock_stepped_back_does_not_keep_a_challenge_alive() -> None:
    desk, clock = _stepped_desk()
    challenge = desk.book.issue(binding(SOFT), PROMPT)
    clock.step_wall_clock(-AN_HOUR)

    await clock.advance(44)
    assert desk.book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST) is challenge
    await clock.advance(1)

    assert clock.now() < challenge.deadline, "the wall clock says there is an hour left"
    with pytest.raises(ChallengeExpiredError):
        desk.book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


async def test_a_wall_clock_stepped_back_does_not_let_a_stale_challenge_be_consumed() -> None:
    desk, clock = _stepped_desk()
    challenge = desk.book.issue(binding(SOFT), PROMPT)
    clock.step_wall_clock(-AN_HOUR)
    await clock.advance(45)

    with pytest.raises(ChallengeExpiredError):
        desk.book.consume(challenge.challenge_id)


async def test_a_wall_clock_stepped_forwards_ends_a_challenge_early() -> None:
    desk, clock = _stepped_desk()
    challenge = desk.book.issue(binding(SOFT), PROMPT)
    await clock.advance(1)

    clock.step_wall_clock(AN_HOUR)

    assert clock.now() > challenge.deadline, "the deadline the client was given has passed"
    with pytest.raises(ChallengeExpiredError):
        desk.book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


async def test_a_long_poll_never_outlasts_the_time_limit_whatever_the_wall_clock_says() -> None:
    desk, clock = _stepped_desk()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    clock.step_wall_clock(-AN_HOUR)
    await clock.advance(40)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge.challenge_id, 10.0))

    await clock.advance(4)
    assert not waiting.done()
    await clock.advance(1)

    assert await finished(waiting) is False, "five of its 45 seconds were left, so it waited five"
    assert desk.telemetry.last(MetricName.CHALLENGE_WAIT, outcome=WaitOutcome.TIMEOUT) == 5.0


async def test_evidence_does_not_outlast_the_time_limit_whatever_the_wall_clock_says() -> None:
    desk, clock = _stepped_desk()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await clock.advance(2)
    assert desk.book.offer(press_seen(clock.now()))
    clock.step_wall_clock(-AN_HOUR)
    await clock.advance(43)

    assert await answer_at_once(desk.book, clock, challenge.challenge_id) is False
    assert clock.sleepers == 0


async def test_a_press_after_the_time_limit_proves_nothing_whatever_the_wall_clock_says() -> None:
    desk, clock = _stepped_desk()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await clock.advance(20)
    clock.step_wall_clock(-30)
    await clock.advance(30)
    press = press_seen(clock.now())
    assert challenge.minted_at < press.observed_at < challenge.deadline, "inside, by the wall"

    assert not desk.book.offer(press), "but the request is fifty seconds old"

    outside = desk.telemetry.total(
        MetricName.WITNESS_EVIDENCE, verdict=EvidenceVerdict.OUTSIDE_WINDOW
    )
    assert outside == 1


async def test_an_expiry_is_noticed_on_the_monotonic_clock_too() -> None:
    desk, clock = _stepped_desk()
    desk.book.issue(binding(WITNESS), PROMPT)
    clock.step_wall_clock(-AN_HOUR)
    await clock.advance(45)

    desk.book.issue(binding(SOFT, LOUNGE), PROMPT)

    (line,) = desk.telemetry.events_named(LogEvent.CHALLENGE_EXPIRED)
    assert line.fields == {"kind": WITNESS, "rounds": 0}


# ------------------------------------------------------------------------------------------------
# The long-poll: on the injected clock, never past the deadline, and clean when cancelled.
# ------------------------------------------------------------------------------------------------


def _waits(desk: Desk, outcome: WaitOutcome) -> int:
    recorded = [m for m in desk.telemetry.metrics if m.metric is MetricName.CHALLENGE_WAIT]
    return sum(1 for m in recorded if m.labels["outcome"] == outcome.value)


async def test_waiting_returns_at_once_when_the_evidence_is_already_there() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(2)
    desk.book.offer(press_seen(desk.clock.now()))

    assert await answer_at_once(desk.book, desk.clock, challenge.challenge_id) is True

    assert desk.clock.sleepers == 0
    assert _waits(desk, WaitOutcome.EVIDENCE) == 1


async def test_waiting_wakes_the_moment_evidence_arrives_mid_wait() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge.challenge_id, 10.0))
    await desk.clock.advance(4)
    assert not waiting.done()

    desk.book.offer(press_seen(desk.clock.now()))
    await desk.clock.settle()

    assert await finished(waiting) is True, "it did not sleep out its ten seconds"
    assert desk.clock.sleepers == 0
    assert desk.telemetry.last(MetricName.CHALLENGE_WAIT, outcome=WaitOutcome.EVIDENCE) == 4.0


async def test_waiting_gives_up_after_its_time_limit() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge.challenge_id, 10.0))

    await desk.clock.advance(9)
    assert not waiting.done()
    await desk.clock.advance(1)

    assert await finished(waiting) is False
    assert desk.telemetry.last(MetricName.CHALLENGE_WAIT, outcome=WaitOutcome.TIMEOUT) == 10.0


async def test_waiting_never_runs_past_the_deadline() -> None:
    desk = open_book(ttl_s=45)
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(40)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge.challenge_id, 10.0))

    await desk.clock.advance(4)
    assert not waiting.done()
    await desk.clock.advance(1)

    assert await finished(waiting) is False, "five seconds were left, so it waited five, not ten"
    assert desk.clock.now() == challenge.deadline


async def test_evidence_does_not_outlast_the_deadline() -> None:
    desk = open_book(ttl_s=45)
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(2)
    desk.book.offer(press_seen(desk.clock.now()))
    await desk.clock.advance(43)

    assert await answer_at_once(desk.book, desk.clock, challenge.challenge_id) is False

    assert desk.clock.sleepers == 0
    assert _waits(desk, WaitOutcome.TIMEOUT) == 1


async def test_waiting_for_a_challenge_the_book_does_not_hold_returns_false_at_once() -> None:
    desk = open_book()

    assert await answer_at_once(desk.book, desk.clock, ChallengeId("never-issued")) is False

    assert desk.clock.sleepers == 0
    assert desk.telemetry.last(MetricName.CHALLENGE_WAIT, kind=None, outcome=WaitOutcome.GONE) == 0


async def test_a_waiter_is_released_when_its_challenge_leaves_the_book() -> None:
    desk = open_book()
    declined = desk.book.issue(binding(WITNESS), PROMPT)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(declined.challenge_id, 10.0))
    await desk.clock.advance(1)

    desk.book.cancel(declined.challenge_id)
    await desk.clock.settle()

    assert await finished(waiting) is False
    assert _waits(desk, WaitOutcome.GONE) == 1

    superseded = desk.book.issue(binding(WITNESS), PROMPT)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(superseded.challenge_id, 10.0))
    await desk.clock.advance(1)
    desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.settle()

    assert await finished(waiting) is False
    assert _waits(desk, WaitOutcome.GONE) == 2


async def test_cancelling_a_waiter_leaves_nothing_behind() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge.challenge_id, 10.0))
    await desk.clock.advance(3)

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    assert desk.clock.sleepers == 0
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert not [m for m in desk.telemetry.metrics if m.metric is MetricName.CHALLENGE_WAIT]
    desk.book.offer(press_seen(desk.clock.now()))
    assert await answer_at_once(desk.book, desk.clock, challenge.challenge_id) is True


async def test_every_wait_is_a_span_that_says_how_it_ended() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    waiting = asyncio.ensure_future(desk.book.wait_for_evidence(challenge.challenge_id, 10.0))
    await desk.clock.advance(10)
    await finished(waiting)
    desk.book.offer(press_seen(desk.clock.now()))
    await answer_at_once(desk.book, desk.clock, challenge.challenge_id)

    spans = desk.telemetry.spans_named(SpanName.CHALLENGE_WAIT)

    assert [span.attributes for span in spans] == [
        {"kind": WITNESS, "outcome": WaitOutcome.TIMEOUT},
        {"kind": WITNESS, "outcome": WaitOutcome.EVIDENCE},
    ]
    assert all(span.finished and span.error_type is None for span in spans)

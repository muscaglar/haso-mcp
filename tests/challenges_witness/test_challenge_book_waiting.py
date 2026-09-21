"""The long-poll: on the injected clock, never past the deadline, and clean when cancelled."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.ids import ChallengeId
from haso_house.ports.telemetry_events import SpanName
from haso_house.ports.telemetry_labels import WaitOutcome
from haso_house.ports.telemetry_metrics import MetricName
from tests.challenges_witness.stage import (
    PROMPT,
    Desk,
    answer_at_once,
    binding,
    finished,
    open_book,
    press_seen,
)

WITNESS = ConfirmationKind.WITNESS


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

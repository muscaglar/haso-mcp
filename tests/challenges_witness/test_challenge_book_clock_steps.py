"""A stepped wall clock cannot stretch a deadline.

A host with no real-time clock starts with the wrong time and has it corrected by NTP in one
step, in either direction. The contract says a challenge lives "never more than 60 seconds":
the book therefore also counts the time on the monotonic clock, which no step touches.
"""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.ports.challenges import ChallengeExpiredError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import EvidenceVerdict, WaitOutcome
from haso_house.ports.telemetry_metrics import MetricName
from tests.challenges_witness.doubles import SteppedClock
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

    assert await desk.book.wait_for_evidence(challenge.challenge_id, 10.0) is False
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

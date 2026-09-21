"""The real clock, and `wait_at_most` on virtual time."""

from __future__ import annotations

import asyncio
from datetime import UTC

import pytest

from haso_house.clock import SystemClock, wait_at_most
from haso_house.ports.clock import Clock
from haso_house.testing.fake_clock import FakeClock


def test_the_system_clock_is_a_clock() -> None:
    clock: Clock = SystemClock()

    assert clock.now().tzinfo is UTC
    assert clock.monotonic() <= clock.monotonic()


async def test_the_system_clock_treats_a_negative_sleep_as_no_sleep() -> None:
    await SystemClock().sleep(-5)


async def test_work_that_finishes_in_time_returns_its_result() -> None:
    clock = FakeClock()

    async def quick() -> str:
        await clock.sleep(1)
        return "done"

    waiting = asyncio.ensure_future(wait_at_most(clock, quick(), 5))
    await clock.advance(1)

    assert await waiting == "done"
    assert clock.sleepers == 0, "the timer was cancelled, nothing is left asleep"


async def test_work_that_takes_too_long_is_cancelled_and_times_out() -> None:
    clock = FakeClock()
    cancelled = asyncio.Event()

    async def slow() -> None:
        try:
            await clock.sleep(60)
        finally:
            cancelled.set()

    waiting = asyncio.ensure_future(wait_at_most(clock, slow(), 5))
    await clock.advance(5)

    with pytest.raises(TimeoutError):
        await waiting
    assert cancelled.is_set()
    assert clock.sleepers == 0


async def test_an_error_in_the_work_is_raised_unchanged() -> None:
    clock = FakeClock()

    async def broken() -> None:
        raise LookupError("no such thing")

    with pytest.raises(LookupError, match="no such thing"):
        await wait_at_most(clock, broken(), 5)
    assert clock.sleepers == 0


async def test_cancelling_the_caller_cancels_the_work_and_leaves_nothing_running() -> None:
    clock = FakeClock()
    cancelled = asyncio.Event()

    async def slow() -> None:
        try:
            await clock.sleep(60)
        finally:
            cancelled.set()

    waiting = asyncio.ensure_future(wait_at_most(clock, slow(), 30))
    await clock.settle()
    waiting.cancel()

    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert cancelled.is_set()
    assert clock.sleepers == 0


async def test_a_result_that_arrives_with_the_deadline_wins() -> None:
    clock = FakeClock()

    async def just_in_time() -> str:
        await clock.sleep(5)
        return "made it"

    waiting = asyncio.ensure_future(wait_at_most(clock, just_in_time(), 5))
    await clock.advance(5)

    assert await waiting == "made it"

"""The real clock, and `wait_at_most` on virtual time."""

from __future__ import annotations

import asyncio
from datetime import UTC

from haso_house.clock import SystemClock
from haso_house.ports import Clock, wait_at_most
from haso_house.testing import FakeClock


def test_the_system_clock_is_a_clock() -> None:
    clock: Clock = SystemClock()

    assert clock.now().tzinfo is UTC
    assert clock.monotonic() <= clock.monotonic()


async def test_a_result_that_arrives_with_the_deadline_wins() -> None:
    clock = FakeClock()

    async def just_in_time() -> str:
        await clock.sleep(5)
        return "made it"

    waiting = asyncio.ensure_future(wait_at_most(clock, just_in_time(), 5))
    await clock.advance(5)

    assert await waiting == "made it"

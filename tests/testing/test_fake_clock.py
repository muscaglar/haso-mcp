"""What every test of a deadline, a timeout or an expiry takes on trust from `FakeClock`.

A clock that woke a sleeper early, out of turn or once only would let such a test pass for the
wrong reason, or hang it. That time moves when it is advanced, those tests see for themselves.
"""

from __future__ import annotations

import asyncio

from haso_house.testing import FakeClock


async def test_a_sleeper_wakes_only_once_its_time_has_come() -> None:
    clock = FakeClock()
    woke_at: list[float] = []

    async def sleeper() -> None:
        await clock.sleep(10)
        woke_at.append(clock.monotonic())

    task = asyncio.ensure_future(sleeper())
    await clock.advance(9.9)
    assert woke_at == []
    assert clock.sleepers == 1

    await clock.advance(0.1)
    await task
    assert woke_at == [10.0]
    assert clock.sleepers == 0


async def test_sleepers_wake_in_deadline_order_and_see_their_own_deadline() -> None:
    clock = FakeClock()
    woke: list[tuple[str, float]] = []

    async def sleeper(name: str, seconds: float) -> None:
        await clock.sleep(seconds)
        woke.append((name, clock.monotonic()))

    tasks = [asyncio.ensure_future(sleeper(name, s)) for name, s in (("late", 30), ("early", 5))]
    await clock.advance(60)
    await asyncio.gather(*tasks)

    assert woke == [("early", 5.0), ("late", 30.0)]
    assert clock.monotonic() == 60.0


async def test_a_task_that_sleeps_again_inside_the_window_is_woken_again() -> None:
    clock = FakeClock()
    ticks: list[float] = []

    async def ticker() -> None:
        for _ in range(3):
            await clock.sleep(10)
            ticks.append(clock.monotonic())

    task = asyncio.ensure_future(ticker())
    await clock.advance(35)

    # Checked before awaiting, so that a clock which wakes a sleeper once only FAILS this test
    # instead of hanging it.
    assert task.done(), "the ticker slept three times inside the window"
    assert ticks == [10.0, 20.0, 30.0]

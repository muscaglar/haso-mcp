from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from haso_house.ports.clock import Clock
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock


def test_a_fake_clock_is_a_clock_that_starts_at_the_elm_epoch() -> None:
    clock: Clock = FakeClock()

    assert clock.now() == ELM_EPOCH
    assert clock.monotonic() == 0.0


def test_a_naive_start_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FakeClock(datetime(2026, 3, 2, 8, 0))  # noqa: DTZ001  (the naive datetime is the test)


async def test_time_moves_only_when_advanced() -> None:
    clock = FakeClock()

    await clock.advance(90)

    assert clock.now() == ELM_EPOCH + timedelta(seconds=90)
    assert clock.monotonic() == 90.0


async def test_time_cannot_go_backwards() -> None:
    with pytest.raises(ValueError, match="forward"):
        await FakeClock().advance(-1)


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
    await task

    assert ticks == [10.0, 20.0, 30.0]


async def test_a_zero_sleep_only_yields() -> None:
    clock = FakeClock()

    await clock.sleep(0)
    await clock.sleep(-3)

    assert clock.monotonic() == 0.0
    assert clock.sleepers == 0


async def test_a_cancelled_sleeper_is_forgotten() -> None:
    clock = FakeClock()
    task = asyncio.ensure_future(clock.sleep(10))
    await clock.settle()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await clock.advance(20)

    assert clock.sleepers == 0

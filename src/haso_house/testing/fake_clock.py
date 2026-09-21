"""Virtual time and predictable ids."""

from __future__ import annotations

import asyncio
import heapq
from datetime import UTC, datetime, timedelta

ELM_EPOCH = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
"""Where a `FakeClock` starts unless told otherwise: a Monday morning at Elm Cottage."""

_SETTLE_ROUNDS = 25


class FakeClock:
    """A `Clock` whose `sleep` returns only when `advance` has moved time far enough.

    Sleepers wake in deadline order, ties in the order they went to sleep, and each runs (and may
    sleep again) before the next one wakes.
    """

    def __init__(self, start: datetime = ELM_EPOCH) -> None:
        if start.tzinfo is None:
            raise ValueError("a FakeClock needs a timezone-aware start")
        self._start = start
        self._elapsed = 0.0
        self._order = 0
        self._sleepers: list[tuple[float, int, asyncio.Future[None]]] = []

    def now(self) -> datetime:
        """Return the virtual wall time (UTC)."""
        return self._start + timedelta(seconds=self._elapsed)

    def monotonic(self) -> float:
        """Return virtual seconds since the clock was created."""
        return self._elapsed

    @property
    def sleepers(self) -> int:
        """How many tasks are asleep on this clock right now."""
        return sum(1 for _, _, waiter in self._sleepers if not waiter.done())

    async def sleep(self, seconds: float) -> None:
        """Suspend until virtual time has moved `seconds` on; zero or less only yields."""
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._order += 1
        heapq.heappush(self._sleepers, (self._elapsed + seconds, self._order, waiter))
        await waiter

    async def advance(self, seconds: float) -> None:
        """Move time forward by `seconds`, waking every sleeper that falls due and letting it run.

        Time stops at each sleeper's deadline while it runs, so it reads the moment it asked for.
        """
        if seconds < 0:
            raise ValueError("time only moves forward")
        target = self._elapsed + seconds
        await self.settle()
        while self._sleepers and self._sleepers[0][0] <= target:
            deadline, _, waiter = heapq.heappop(self._sleepers)
            self._elapsed = max(self._elapsed, deadline)
            if not waiter.done():
                waiter.set_result(None)
                await self.settle()
        self._elapsed = target
        await self.settle()

    async def settle(self) -> None:
        """Yield to the event loop until ready tasks have run; call it after poking a fake."""
        for _ in range(_SETTLE_ROUNDS):
            await asyncio.sleep(0)


class SequentialIdSource:
    """A predictable `IdSource`: mints `id-1`, `id-2`, ... and keeps them, in order, in `minted`."""

    def __init__(self, prefix: str = "id") -> None:
        self._prefix = prefix
        self.minted: list[str] = []

    def new_id(self) -> str:
        """Return the next id in the sequence."""
        self.minted.append(f"{self._prefix}-{len(self.minted) + 1}")
        return self.minted[-1]

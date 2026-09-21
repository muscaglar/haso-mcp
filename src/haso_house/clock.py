"""The real clock, and the one way to bound a wait on ANY clock.

`SystemClock` is the production implementation of `haso_house.ports.clock.Clock` and, with the
fake clock, one of the two places allowed to touch the real time functions. `wait_at_most` gives
every timeout in the code base (a service call, a long-poll, a Home Assistant request) the same
semantics, and makes all of them run on virtual time in tests.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from datetime import UTC, datetime

from haso_house.ports.clock import Clock


class SystemClock:
    """The host's clock. Stateless; create one in the composition root and share it."""

    def now(self) -> datetime:
        """Return the current wall time, timezone-aware, in UTC."""
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """Return seconds from an arbitrary origin that never go backwards."""
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        """Suspend the calling task for `seconds`; zero or less yields once and returns."""
        await asyncio.sleep(max(0.0, seconds))


async def wait_at_most[ResultT](clock: Clock, work: Awaitable[ResultT], seconds: float) -> ResultT:
    """Await `work`, but for no longer than `seconds` as measured by `clock`.

    `work` runs as a task owned by this call: whichever way the call ends (result, error, timeout
    or the caller's cancellation), that task has finished or has been cancelled AND awaited before
    this function returns, so nothing is left running. When `work` finishes in the same instant
    the time runs out, its result wins.

    Raises:
        TimeoutError: `seconds` passed first. `work` was cancelled.
    """
    job = asyncio.ensure_future(work)
    timer = asyncio.ensure_future(clock.sleep(seconds))
    try:
        await asyncio.wait({job, timer}, return_when=asyncio.FIRST_COMPLETED)
        if job.done():
            return job.result()
        raise TimeoutError(f"no result within {seconds} s")
    finally:
        for task in (job, timer):
            task.cancel()
        await asyncio.gather(job, timer, return_exceptions=True)

"""Time and identifiers: the Clock port, the one way to bound a wait, and the IdSource port."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Wall time, elapsed time and sleeping, so that tests run on virtual time."""

    def now(self) -> datetime:
        """Return the current wall time as a timezone-aware UTC datetime.

        It may jump when the host's clock is corrected.
        """
        ...

    def monotonic(self) -> float:
        """Return seconds from an arbitrary origin that never go backwards, for durations."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Suspend the calling task for `seconds`; zero or negative returns at once.

        Cancelling it leaves nothing behind.
        """
        ...


# Lives beside the port it is built on, so that the adapter, which sees ports only, can use it.
async def wait_at_most[ResultT](clock: Clock, work: Awaitable[ResultT], seconds: float) -> ResultT:
    """Await `work` for at most `seconds` on `clock`; a result that arrives as time runs out wins.

    `work` runs as a task this call owns: however the call ends, the caller's cancellation
    included, that task has finished or was cancelled and awaited before this returns.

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


class IdSource(Protocol):
    """Mints the identifiers of requests, decisions, challenges and outbox items."""

    def new_id(self) -> str:
        """Return a fresh URL-safe identifier, never repeated: at least 128 bits from a CSPRNG."""
        ...

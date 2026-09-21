"""Time and identifiers: the Clock port, the one way to bound a wait, and the IdSource port."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import datetime
from typing import Protocol

# ------------------------------------------------------------------------------------------------
# The clock port: the only source of time and delay, and the one way to bound a wait.
#
# `wait_at_most` gives every timeout in the code base (a service call, a long-poll, a Home
# Assistant request, an audit write) the same semantics, and makes all of them run on virtual time
# in tests. It lives beside the port it is built on so that the adapter, which sees ports only,
# can use it.
# ------------------------------------------------------------------------------------------------


class Clock(Protocol):
    """Wall time, elapsed time and sleeping, so that tests run on virtual time.

    `time.time()`, `datetime.now()` and `asyncio.sleep()` are banned outside the two
    implementations (`haso_house.clock.SystemClock`, `haso_house.testing.FakeClock`).
    To bound a wait, use `wait_at_most` below, which is built on `sleep`.
    """

    def now(self) -> datetime:
        """Return the current wall time as a timezone-aware UTC datetime.

        Use it for anything a person will read (audit records, deadlines shown to clients). It
        may jump when the host's clock is corrected.
        """
        ...

    def monotonic(self) -> float:
        """Return seconds from an arbitrary origin that never go backwards.

        Use it for durations, rate limits and back-off. Only differences are meaningful.
        """
        ...

    async def sleep(self, seconds: float) -> None:
        """Suspend the calling task for `seconds` (zero or negative returns at once).

        Cancellation is a normal outcome: a cancelled sleep raises `asyncio.CancelledError` and
        leaves nothing behind.
        """
        ...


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


# ------------------------------------------------------------------------------------------------
# The id source port: where fresh identifiers come from (randomness is an outside-world effect).
# ------------------------------------------------------------------------------------------------


class IdSource(Protocol):
    """Mints identifiers for requests, decisions, challenges and outbox items.

    One source serves them all, so every id has the strength the most sensitive one needs: a
    challenge id is the only thing standing between a client and somebody else's confirmation.
    The real implementation is `haso_house.identifiers.RandomIdSource`; tests use
    `haso_house.testing.SequentialIdSource` to get predictable values.
    """

    def new_id(self) -> str:
        """Return a fresh URL-safe identifier carrying at least 128 bits from the system's CSPRNG.

        Never returns the same value twice. Callers wrap it in the NewType they need
        (`ChallengeId(ids.new_id())`) and must not parse meaning out of it.
        """
        ...

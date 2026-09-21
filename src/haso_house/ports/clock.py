"""The clock port: the only source of time and delay in the code base."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Wall time, elapsed time and sleeping, so that tests run on virtual time.

    `time.time()`, `datetime.now()` and `asyncio.sleep()` are banned outside the two
    implementations (`haso_house.clock.SystemClock`, `haso_house.testing.fake_clock.FakeClock`).
    To bound a wait, use `haso_house.clock.wait_at_most`, which is built on `sleep`.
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

"""The real clock.

`SystemClock` is the production implementation of `haso_house.ports.Clock` and, with the
fake clock, one of the two places allowed to touch the real time functions.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime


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

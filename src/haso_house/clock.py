"""The real clock and the real randomness.

`SystemClock` is the production `haso_house.ports.Clock` and, with the fake clock, one of the two
places allowed to touch the real time functions. `RandomIdSource` is the production `IdSource`.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from datetime import UTC, datetime

ID_BYTES = 16
"""128 bits: enough that a challenge id or an outbox token cannot be guessed."""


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


class RandomIdSource:
    """Mints 128-bit URL-safe identifiers with `secrets`. Stateless; share one instance."""

    def new_id(self) -> str:
        """Return a fresh identifier of 22 URL-safe characters."""
        return secrets.token_urlsafe(ID_BYTES)

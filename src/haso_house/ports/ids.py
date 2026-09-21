"""The id source port: where fresh identifiers come from (randomness is an outside-world effect)."""

from __future__ import annotations

from typing import Protocol


class IdSource(Protocol):
    """Mints identifiers for requests, decisions, challenges and outbox items.

    One source serves them all, so every id has the strength the most sensitive one needs: a
    challenge id is the only thing standing between a client and somebody else's confirmation.
    The real implementation is `haso_house.identifiers.RandomIdSource`; tests use
    `haso_house.testing.fake_ids.SequentialIdSource` to get predictable values.
    """

    def new_id(self) -> str:
        """Return a fresh URL-safe identifier carrying at least 128 bits from the system's CSPRNG.

        Never returns the same value twice. Callers wrap it in the NewType they need
        (`ChallengeId(ids.new_id())`) and must not parse meaning out of it.
        """
        ...

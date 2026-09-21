"""A predictable `IdSource`, so a test can say which id it expects."""

from __future__ import annotations


class SequentialIdSource:
    """Mints `id-1`, `id-2`, ... in order. NOT unguessable; test-only.

    Attributes:
        minted: Every id handed out so far, in order.
    """

    def __init__(self, prefix: str = "id") -> None:
        self._prefix = prefix
        self.minted: list[str] = []

    def new_id(self) -> str:
        """Return the next id in the sequence."""
        self.minted.append(f"{self._prefix}-{len(self.minted) + 1}")
        return self.minted[-1]

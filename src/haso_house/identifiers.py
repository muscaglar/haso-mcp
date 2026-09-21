"""The production `IdSource`: unguessable identifiers from the operating system's CSPRNG."""

from __future__ import annotations

import secrets

ID_BYTES = 16
"""128 bits: enough that a challenge id or an outbox token cannot be guessed."""


class RandomIdSource:
    """Mints 128-bit URL-safe identifiers with `secrets`. Stateless; share one instance."""

    def new_id(self) -> str:
        """Return a fresh identifier of 22 URL-safe characters."""
        return secrets.token_urlsafe(ID_BYTES)

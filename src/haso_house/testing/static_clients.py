"""A `ClientDirectory` over a clients document held in memory."""

from __future__ import annotations

import hmac

from haso_house.domain.client_keys import ClientsDocument, KeyCheck, KeyStatus, key_hash
from haso_house.domain.clients import Client
from haso_house.domain.ids import ClientId
from haso_house.ports.clock import Clock


class StaticClientDirectory:
    """The test double for `ClientDirectory`: no file, no reload, the same answers.

    It compares every stored hash in constant time like the real registry, so a test that goes
    through it exercises the same `KeyCheck` outcomes: VALID (also for a suspended client),
    EXPIRED with its owner, UNKNOWN.
    """

    def __init__(self, document: ClientsDocument, clock: Clock) -> None:
        self._document = document
        self._clock = clock

    @property
    def serial(self) -> int:
        """The serial of the document in force."""
        return self._document.serial

    def authenticate(self, presented_key: str) -> KeyCheck:
        """Check a key against every stored hash."""
        presented = key_hash(presented_key)
        now = self._clock.now()
        result = KeyCheck(KeyStatus.UNKNOWN)
        for entry in self._document.entries:
            for credential in entry.keys:
                if hmac.compare_digest(presented, credential.sha256):
                    live = credential.is_valid_at(now)
                    result = KeyCheck(KeyStatus.VALID if live else KeyStatus.EXPIRED, entry.client)
        return result

    def get(self, client_id: ClientId) -> Client | None:
        """Return the client with this id, or None."""
        found = (e.client for e in self._document.entries if e.client.client_id == client_id)
        return next(found, None)

    def everyone(self) -> tuple[Client, ...]:
        """Return every client, in document order."""
        return tuple(entry.client for entry in self._document.entries)

    def replace(self, document: ClientsDocument) -> None:
        """Swap the document, as a reload after an edit of clients.yaml would."""
        self._document = document

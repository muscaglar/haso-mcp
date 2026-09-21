"""Storage ports: the audit trail, the outbox's durable store, and where client keys come from.

Each has a durable implementation in the core (`haso_house.audit`, `haso_house.outbox`,
`haso_house.keys`) and an in-memory one in `haso_house.testing.memory_stores`. All of them do
blocking disk work behind `async` methods, off the event loop.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain.audit import AuditRecord
from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.errors import HasoError
from haso_house.domain.ids import OutboxItemId
from haso_house.domain.outbox import OutboxItem


class AuditWriteError(HasoError):
    """An audit record could not be made durable.

    Attribution lives only in the audit trail, because Home Assistant sees every action as one
    user. So a use case that cannot record a DECISION does not act: it answers `unavailable` with
    reason `audit_unavailable`. A record written after the fact (an execution, a finished call)
    that fails is logged at `error` and counted, and the result stands.
    """


class AuditSink(Protocol):
    """The append-only audit trail.

    The durable implementation rotates its file at a size budget and keeps a fixed number of old
    files, so that this server alone can never fill the disk it depends on.
    """

    async def record(self, record: AuditRecord) -> None:
        """Append one record. Returns once it is durable; records are never edited or removed.

        Raises:
            AuditWriteError: The record could not be written.
        """
        ...

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        """Return the newest `limit` records, oldest of them first. Unreadable lines are skipped."""
        ...


class OutboxStoreError(HasoError):
    """The outbox's durable store could not be read or written."""


class OutboxStore(Protocol):
    """Durable storage for queued announcements, so that a restart does not lose them.

    It stores and forgets; it has no opinion on expiry, ownership or order. Those belong to
    `haso_house.outbox`, which is its only caller.
    """

    async def load(self) -> tuple[OutboxItem, ...]:
        """Return every stored item that was not discarded, in the order it was put.

        Raises:
            OutboxStoreError: The store could not be read.
        """
        ...

    async def put(self, item: OutboxItem) -> None:
        """Store one item durably.

        Raises:
            OutboxStoreError: The item could not be written.
        """
        ...

    async def discard(self, item_id: OutboxItemId) -> None:
        """Forget one item. Discarding an unknown id is not an error.

        Raises:
            OutboxStoreError: The store could not be written.
        """
        ...


class KeySourceError(HasoError):
    """clients.yaml is missing, unreadable or invalid. The message never contains key material."""


class KeySource(Protocol):
    """Where the clients document comes from. Holds key HASHES only, never a key."""

    async def load(self) -> ClientsDocument:
        """Read and validate the whole document.

        The key registry calls this at start-up and on every reload. When a reload fails, the
        registry keeps serving the document it already has.

        Raises:
            KeySourceError: The document cannot be read or is invalid.
        """
        ...

    async def fingerprint(self) -> str:
        """Return a cheap token that changes whenever the document may have changed.

        The file source answers with modification time and size. The key registry compares it
        every few seconds (`reload_if_changed`) and reloads on a difference; that poll, together
        with a reload on SIGHUP, is how deleting a client's line revokes its key within seconds.

        Raises:
            KeySourceError: The document cannot be examined.
        """
        ...


class OutboxCue(Protocol):
    """A hint to a connected node that its outbox changed, so it need not wait for its next poll.

    Payload-free and best-effort. A node always re-reads its outbox on connect and every 30 s,
    so a lost cue costs latency, never an announcement. The adapter implements it over the
    protocol's change notifications; the core only knows this port.
    """

    async def cue(self, outbox_uri: str) -> None:
        """Tell whoever watches `outbox_uri` to fetch it again. Never raises."""
        ...

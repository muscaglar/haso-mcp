"""Storage ports: the audit trail, the outbox store and its cue, the key source, the queue.

Each has a durable implementation in the core (`haso_house.audit`, `haso_house.outbox`,
`haso_house.keys`) and an in-memory double in `haso_house.testing`.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain import (
    AnnouncementDraft,
    AuditRecord,
    ClientId,
    ClientsDocument,
    HasoError,
    OutboxAck,
    OutboxItem,
    OutboxItemId,
)

# ------------------------------------------------------------------------------------------------
# Storage ports: the audit trail, the outbox's durable store, and where client keys come from.
# ------------------------------------------------------------------------------------------------


class AuditWriteError(HasoError):
    """An audit record could not be made durable.

    Attribution lives only in the audit trail, because Home Assistant sees every action as one
    user. So a use case that cannot record a DECISION does not act: it answers `unavailable` with
    reason `audit_unavailable`. A record written after the fact (an execution, a finished call)
    that fails is logged at `error` and counted, and the result stands.
    """


class AuditReadError(HasoError):
    """The audit trail could not be read at all. An unreadable LINE is skipped, not an error."""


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
        """Return the newest `limit` records, oldest of them first. Unreadable lines are skipped.

        Raises:
            AuditReadError: The trail exists but could not be read.
        """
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

        The file source answers with modification time, size and inode. The key registry compares it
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


# ------------------------------------------------------------------------------------------------
# The announcement queue port: what automations put in and nodes take out.
# ------------------------------------------------------------------------------------------------


class OutboxAccessError(HasoError):
    """An outbox was addressed with a URI that is unknown or belongs to another client."""


class OutboxFullError(HasoError):
    """The target already has `MAX_OUTBOX_DEPTH` unexpired announcements waiting."""


class AnnouncementQueue(Protocol):
    """Per-client queue of announcements (`haso_house.outbox.Outbox`), durable via `OutboxStore`."""

    def uri_for(self, client_id: ClientId) -> str:
        """Return the client's outbox URI: unguessable, stable for the life of the process.

        No longer than that: a restart gives every node a new URI, which is why `node_hello`
        hands it out on every call and a node adopts it from every answer.
        """
        ...

    async def enqueue(self, draft: AnnouncementDraft, posted_by: ClientId) -> OutboxItem:
        """Queue an announcement for `draft.target`, stamped tainted (its text is not ours).

        Making the item durable is the LAST thing the call waits for: a caller that gives up
        earlier has queued nothing. One that gives up during that last write may have queued it.

        Raises:
            OutboxFullError: The target's queue is at `MAX_OUTBOX_DEPTH`; nothing was queued.
            OutboxStoreError: The item could not be made durable; nothing was queued.
        """
        ...

    async def read(self, uri: str, reader: ClientId) -> tuple[OutboxItem, ...]:
        """Return the reader's unexpired items, HIGH priority first, then oldest first.

        The URI is a capability for cues only; the reader's authenticated identity is still
        checked against it.

        Raises:
            OutboxAccessError: The URI is unknown or is not the reader's own.
        """
        ...

    async def acknowledge(self, reader: ClientId, ack: OutboxAck) -> OutboxItem | None:
        """Remove the acknowledged item and return it; None when the reader has no such item.

        Raises:
            OutboxStoreError: The removal could not be made durable.
        """
        ...

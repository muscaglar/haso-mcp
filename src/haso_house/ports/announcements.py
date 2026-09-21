"""The announcement queue port: what automations put in and nodes take out."""

from __future__ import annotations

from typing import Protocol

from haso_house.domain.errors import HasoError
from haso_house.domain.ids import ClientId
from haso_house.domain.outbox import AnnouncementDraft, OutboxAck, OutboxItem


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

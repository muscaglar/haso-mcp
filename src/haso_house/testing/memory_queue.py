"""An in-memory `AnnouncementQueue`, for tests of the announce hook and the node's outbox."""

from __future__ import annotations

from datetime import timedelta

from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import (
    MAX_OUTBOX_DEPTH,
    OUTBOX_URI_PREFIX,
    AnnouncementDraft,
    OutboxAck,
    OutboxItem,
    OutboxPriority,
)
from haso_house.ports.announcements import OutboxAccessError, OutboxFullError
from haso_house.ports.clock import Clock
from haso_house.ports.ids import IdSource
from haso_house.ports.stores import OutboxStoreError


class InMemoryAnnouncementQueue:
    """The test double for `AnnouncementQueue`. Its URIs are PREDICTABLE; never use it for real.

    Attributes:
        failing: While True, `enqueue` and `acknowledge` raise `OutboxStoreError`.
        acks: Every acknowledgement that removed an item, in order.
    """

    def __init__(self, clock: Clock, ids: IdSource) -> None:
        self._clock = clock
        self._ids = ids
        self._items: dict[OutboxItemId, OutboxItem] = {}
        self.failing = False
        self.acks: list[OutboxAck] = []

    def uri_for(self, client_id: ClientId) -> str:
        """Return `house://outbox/test-<client id>`."""
        return f"{OUTBOX_URI_PREFIX}test-{client_id}"

    async def enqueue(self, draft: AnnouncementDraft, posted_by: ClientId) -> OutboxItem:
        """Queue one item, stamped tainted, unless the store "fails" or the queue is full."""
        self._check()
        if len(self._waiting(draft.target)) >= MAX_OUTBOX_DEPTH:
            raise OutboxFullError("the target's outbox is full")
        now = self._clock.now()
        item = OutboxItem(
            item_id=OutboxItemId(self._ids.new_id()),
            client_id=draft.target,
            text=draft.text,
            priority=draft.priority,
            created_at=now,
            expires_at=now + timedelta(seconds=draft.ttl_s),
            tainted=True,
            posted_by=posted_by,
        )
        self._items[item.item_id] = item
        return item

    async def read(self, uri: str, reader: ClientId) -> tuple[OutboxItem, ...]:
        """Return the reader's unexpired items, HIGH first, then oldest first."""
        if uri != self.uri_for(reader):
            raise OutboxAccessError("that outbox is not the reader's own")
        waiting = self._waiting(reader)
        return tuple(sorted(waiting, key=lambda i: i.priority is not OutboxPriority.HIGH))

    async def acknowledge(self, reader: ClientId, ack: OutboxAck) -> OutboxItem | None:
        """Remove the reader's item and return it; None when it has no such item."""
        self._check()
        item = self._items.get(ack.item_id)
        if item is None or item.client_id != reader:
            return None
        self.acks.append(ack)
        return self._items.pop(ack.item_id)

    def _waiting(self, client_id: ClientId) -> list[OutboxItem]:
        now = self._clock.now()
        return [
            item
            for item in self._items.values()
            if item.client_id == client_id and not item.is_expired(now)
        ]

    def _check(self) -> None:
        if self.failing:
            raise OutboxStoreError("the in-memory announcement queue was told to fail")

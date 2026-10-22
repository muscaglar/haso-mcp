"""In-memory stores, announcement queue and outbox cue, each able to fail on demand."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from haso_house.domain import (
    MAX_OUTBOX_DEPTH,
    OUTBOX_URI_PREFIX,
    AgentScene,
    AnnouncementDraft,
    AuditKind,
    AuditRecord,
    ClientId,
    ClientsDocument,
    OutboxAck,
    OutboxItem,
    OutboxItemId,
    OutboxPriority,
    SceneId,
    saved_beside,
    without,
)
from haso_house.ports import (
    AuditReadError,
    AuditWriteError,
    Clock,
    IdSource,
    KeySourceError,
    OutboxAccessError,
    OutboxFullError,
    OutboxStoreError,
    SceneStoreError,
)


class InMemoryAuditSink:
    """An `AuditSink` that keeps records in a list.

    Attributes:
        records: Everything recorded so far, oldest first.
        failing: While True, `record` raises `AuditWriteError` and `tail` raises `AuditReadError`.
    """

    def __init__(self) -> None:
        self.records: list[AuditRecord] = []
        self.failing = False

    async def record(self, record: AuditRecord) -> None:
        """Append one record, or raise when told to fail."""
        if self.failing:
            raise AuditWriteError("the in-memory audit sink was told to fail")
        self.records.append(record)

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        """Return the newest `limit` records, oldest of them first, or raise when told to fail."""
        if self.failing:
            raise AuditReadError("the in-memory audit sink was told to fail")
        return tuple(self.records[-limit:]) if limit > 0 else ()

    def of_kind(self, kind: AuditKind) -> list[AuditRecord]:
        """Return the records of one kind, oldest first."""
        return [record for record in self.records if record.kind is kind]


class InMemoryOutboxStore:
    """An `OutboxStore` in a dict. Hand one instance to a second `Outbox` to imitate a restart.

    While `failing` is True, every method raises `OutboxStoreError`.
    """

    def __init__(self) -> None:
        self._items: dict[OutboxItemId, OutboxItem] = {}
        self.failing = False

    async def load(self) -> tuple[OutboxItem, ...]:
        """Return the stored items in the order they were put."""
        self._check()
        return tuple(self._items.values())

    async def put(self, item: OutboxItem) -> None:
        """Store one item."""
        self._check()
        self._items[item.item_id] = item

    async def discard(self, item_id: OutboxItemId) -> None:
        """Forget one item; unknown ids are ignored."""
        self._check()
        self._items.pop(item_id, None)

    def _check(self) -> None:
        if self.failing:
            raise OutboxStoreError("the in-memory outbox store was told to fail")


class InMemoryKeySource:
    """A `KeySource` serving a document held in memory.

    Attributes:
        loads: How many times `load` was called, to assert on reloads.
        failing: While True, `load` and `fingerprint` raise `KeySourceError`.
    """

    def __init__(self, document: ClientsDocument) -> None:
        self._document = document
        self._edits = 0
        self.loads = 0
        self.failing = False

    async def load(self) -> ClientsDocument:
        """Return the current document, or raise when told to fail."""
        self.loads += 1
        if self.failing:
            raise KeySourceError("the in-memory key source was told to fail")
        return self._document

    async def fingerprint(self) -> str:
        """Return a token that changes with every `replace`, as a file's mtime would."""
        if self.failing:
            raise KeySourceError("the in-memory key source was told to fail")
        return f"edit-{self._edits}"

    def replace(self, document: ClientsDocument) -> None:
        """Swap the document, as an edit of clients.yaml would; the next `load` sees it."""
        self._document = document
        self._edits += 1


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

    async def enqueue(self, draft: AnnouncementDraft) -> OutboxItem:
        """Queue one item; raises `OutboxFullError` when the target is full."""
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
            tainted=draft.tainted,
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


class RecordingOutboxCue:
    """An `OutboxCue` and a `ToolsCue` that notify nobody.

    Attributes:
        cues: Every cued outbox URI, in order.
        tools_cues: How many times every node was told to list its tools again.
    """

    def __init__(self) -> None:
        self.cues: list[str] = []
        self.tools_cues = 0

    async def cue(self, outbox_uri: str) -> None:
        """Remember that `outbox_uri` was cued."""
        self.cues.append(outbox_uri)

    async def tools_changed(self) -> None:
        """Count one "list your tools again"."""
        self.tools_cues += 1


class InMemorySceneStore:
    """An `AgentSceneStore` in a tuple, under the rules the file keeps (`saved_beside`, `without`).

    Attributes:
        failing: While True, every method raises `SceneStoreError`.
    """

    def __init__(self, scenes: Iterable[AgentScene] = ()) -> None:
        self._scenes = tuple(scenes)
        self._edits = 0
        self.failing = False

    @property
    def scenes(self) -> tuple[AgentScene, ...]:
        """Every scene stored, in order: what the file would hold."""
        return self._scenes

    async def fingerprint(self) -> str:
        """Return a token that changes with every write, as a file's mtime would."""
        self._check()
        return f"edit-{self._edits}"

    async def load(self) -> tuple[AgentScene, ...]:
        """Return every scene, in order."""
        self._check()
        return self._scenes

    async def save(
        self, scene: AgentScene, most: int
    ) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        """Keep `scene` in place of the one of its name; raises `SceneLimitError` when full."""
        self._check()
        kept, replaced = saved_beside(self._scenes, scene, most)
        self.edit(kept)
        return kept, replaced

    async def delete(self, scene_id: SceneId) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        """Forget one scene; return every scene left, and the one forgotten."""
        self._check()
        kept, gone = without(self._scenes, scene_id)
        if gone is not None:
            self.edit(kept)
        return kept, gone

    def edit(self, scenes: Iterable[AgentScene]) -> None:
        """Replace every scene, as the command line or a hand edit of the file would."""
        self._scenes = tuple(scenes)
        self._edits += 1

    def _check(self) -> None:
        if self.failing:
            raise SceneStoreError("the in-memory scene store was told to fail")

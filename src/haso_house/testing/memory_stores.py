"""In-memory implementations of the storage ports, each able to fail on demand."""

from __future__ import annotations

from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.ids import OutboxItemId
from haso_house.domain.outbox import OutboxItem
from haso_house.ports.stores import AuditWriteError, KeySourceError, OutboxStoreError


class InMemoryAuditSink:
    """An `AuditSink` that keeps records in a list.

    Attributes:
        records: Everything recorded so far, oldest first.
        failing: While True, `record` raises `AuditWriteError`, to test the fail-closed path.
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
        """Return the newest `limit` records, oldest of them first."""
        return tuple(self.records[-limit:]) if limit > 0 else ()

    def of_kind(self, kind: AuditKind) -> list[AuditRecord]:
        """Return the records of one kind, oldest first."""
        return [record for record in self.records if record.kind is kind]


class InMemoryOutboxStore:
    """An `OutboxStore` that keeps items in a dict. Survives "restarts" within one test.

    Hand the same instance to a second `Outbox` to imitate a server restart.

    Attributes:
        failing: While True, every method raises `OutboxStoreError`.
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

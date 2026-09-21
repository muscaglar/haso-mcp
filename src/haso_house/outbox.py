"""The announcement outbox: a per-client queue of things to say, and the file that keeps it.

An automation posts an announcement for one node; the node reads its outbox, speaks each item and
acknowledges it. `Outbox` owns every rule: whose item it is, what is still worth saying, in which
order, and how many may wait. `JsonlOutboxStore` only stores and forgets, so that a restart loses
nothing. Announcement text is a third party's words: it is written to that file and nowhere else.
"""

from __future__ import annotations

import asyncio
import contextvars
import hmac
import json
import os
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from haso_house.domain import (
    MAX_OUTBOX_DEPTH,
    OUTBOX_URI_PREFIX,
    AnnouncementDraft,
    ClientId,
    HasoError,
    OutboxAck,
    OutboxItem,
    OutboxItemId,
    OutboxPriority,
)
from haso_house.ports import (
    Clock,
    IdSource,
    LogEvent,
    MetricName,
    OutboxAccessError,
    OutboxEvent,
    OutboxFullError,
    OutboxStore,
    OutboxStoreError,
    StoreOperation,
    Telemetry,
    wait_at_most,
)

STORE_TIMEOUT_S = 5.0
"""Longest wait for the durable store: a dying disk must not hold a request for ever."""
MIN_URI_SECRET_BYTES = 16
COMPACT_AFTER_APPENDS = 512
"""Appends between two rewrites of the file, which bounds it to the live items plus this many."""
_OWNER_ONLY = 0o600
_URI_CONTEXT = b"haso-mcp outbox uri\x00"
_PUT, _DISCARD = "put", "discard"


class WeakUriSecretError(HasoError, ValueError):
    """The secret that outbox URIs are derived from is too short to make them unguessable."""


class JsonlOutboxStore:
    """An `OutboxStore` in one JSON-lines file: a line for every `put`, a line for every `discard`.

    - CRASHES. The file only grows by appending, synced to the disk, and every record STARTS with
      its line break, so a torn tail never swallows the record after it. A line that cannot be
      read is skipped and counted, never fatal: one lost announcement beats a server that cannot
      start. A damaged file is copied to `<name>.damaged` before the repair erases the evidence.
    - BOUNDED. Dead lines go when the file is rewritten: at `load`, where a failure only sets
      `compaction_failed`, and every `COMPACT_AFTER_APPENDS` appends, where a failure fails the
      `put` before it wrote anything: a file that cannot shrink must not grow.
    - PRIVATE. The file, its damaged copy and its temporary twin are created for their owner only.
    - ONE WORKER. File work runs in order on the store's own thread, and a thread cannot be
      stopped. When the caller of a `put` gives up (time limit, cancellation, error) its line may
      still land, so the store forgets the item again: right after the late write, or at its
      next operation. Only a crash between those two lines brings such an item back.

    Attributes:
        unreadable_lines: How many lines the last `load` had to skip.
        compaction_failed: Whether the last `load` read the file but could not tidy it.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="outbox-store")
        self._abandoned: deque[OutboxItemId] = deque()
        self._appended = 0
        self.unreadable_lines = 0
        self.compaction_failed = False

    async def load(self) -> tuple[OutboxItem, ...]:
        """Return every stored item that was not discarded, in the order it was put."""
        return await self._on_worker("read", self._load)

    async def put(self, item: OutboxItem) -> None:
        """Append one item; returns once it has reached the disk."""
        try:
            await self._on_worker("written", lambda: self._append(_put_line(item)))
        except BaseException:
            self._abandoned.append(item.item_id)  # Its line may land regardless: see ONE WORKER.
            raise

    async def discard(self, item_id: OutboxItemId) -> None:
        """Append a line that forgets one item. An unknown id is not an error."""
        await self._on_worker("written", lambda: self._append(_discard_line(item_id)))

    async def _on_worker[T](self, verb: str, work: Callable[[], T]) -> T:
        try:
            return await asyncio.get_running_loop().run_in_executor(self._worker, work)
        except OSError as error:
            raise OutboxStoreError(f"the outbox file could not be {verb}") from error

    def _load(self) -> tuple[OutboxItem, ...]:
        self._undo_abandoned()
        lines = self._lines()
        live, self.unreadable_lines = _replay(lines)
        self.compaction_failed = False
        try:
            if self.unreadable_lines:  # No copy, no repair: the evidence then stays where it is.
                damaged = self._path.with_name(f"{self._path.name}.damaged")
                _write_durably(damaged, os.O_TRUNC, self._path.read_bytes())
            if len(lines) != len(live):
                self._rewrite(live.values())
        except OSError:
            self.compaction_failed = True  # Housekeeping only: every readable item WAS read.
        return tuple(live.values())

    def _append(self, line: bytes) -> None:
        # Compacting BEFORE any append: a failure here never follows a write that landed.
        if self._appended >= COMPACT_AFTER_APPENDS:
            self._rewrite(_replay(self._lines())[0].values())
        self._undo_abandoned()  # Before: this line may put the same item again, to stay.
        self._write(line)
        self._undo_abandoned()  # After: this very write, if its caller left while the disk hung.

    def _undo_abandoned(self) -> None:
        while self._abandoned:
            self._write(_discard_line(self._abandoned[0]))
            self._abandoned.popleft()  # Only now: a failed undo is tried again next time.

    def _write(self, line: bytes) -> None:
        self._appended += 1  # Counted first: a write that fails may have landed all the same.
        _write_durably(self._path, os.O_APPEND, line)

    def _lines(self) -> list[bytes]:
        data = self._path.read_bytes() if self._path.exists() else b""
        return [line for line in data.split(b"\n") if line.strip()]

    def _rewrite(self, live: Iterable[OutboxItem]) -> None:
        temporary = self._path.with_name(f"{self._path.name}.tmp")
        _write_durably(temporary, os.O_TRUNC, b"".join(_put_line(item) for item in live))
        temporary.replace(self._path)
        self._appended = 0


class Outbox:
    """The `AnnouncementQueue`: what waits for each node, durable through an `OutboxStore`.

    - OWNERSHIP. An outbox URI is an HMAC of the client id under `uri_secret`: unguessable, and
      stable while the process lives. It is a capability for cues, NOT a credential: a read must
      present the URI of the AUTHENTICATED reader, and another client's URI, a guess and a
      malformed one fail identically. Only its owner can acknowledge an item.
    - TAINT. Every item is stamped tainted, also when it comes back from disk: an automation
      templated the text, and no file can clean it.
    - BOUNDS. At most `MAX_OUTBOX_DEPTH` unexpired items wait for one client, whatever `load`
      found. What is expired or past that cap is neither delivered nor counted, but forgotten.
    - DURABLE FIRST. Memory changes only after the store confirmed, within `STORE_TIMEOUT_S`, so
      a store failure queues and removes nothing. Undoing a write that lands late is the store's.
    - SILENCE. Announcement text, item ids, URIs and a person's answer never reach telemetry.

    Raises:
        WeakUriSecretError: `uri_secret` is shorter than `MIN_URI_SECRET_BYTES`.
    """

    def __init__(
        self,
        store: OutboxStore,
        clock: Clock,
        ids: IdSource,
        telemetry: Telemetry,
        *,
        uri_secret: bytes,
    ) -> None:
        if len(uri_secret) < MIN_URI_SECRET_BYTES:
            raise WeakUriSecretError(f"uri_secret needs at least {MIN_URI_SECRET_BYTES} bytes")
        self._store = store
        self._clock = clock
        self._ids = ids
        self._telemetry = telemetry
        self._uri_secret = bytes(uri_secret)
        self._items: dict[OutboxItemId, OutboxItem] = {}
        self._delivered: set[OutboxItemId] = set()
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        """Take over what the store kept across a restart; call once, before serving.

        Of more items than the cap for one client (a restored file), those a read delivers
        first are kept; the rest go the way of expired ones, `outbox.expired` included.

        Raises:
            OutboxStoreError: The store could not be read. Nothing was loaded.
        """
        async with self._lock:
            stored = await self._store_call(StoreOperation.LOAD, self._store.load())
            self._items = {item.item_id: replace(item, tainted=True) for item in stored}
            await self._sweep()
            self._report_depth({item.client_id for item in self._items.values()})

    def uri_for(self, client_id: ClientId) -> str:
        """Return the client's outbox URI: unguessable, stable for the life of the process."""
        message = _URI_CONTEXT + client_id.encode("utf-8", "surrogatepass")
        token = hmac.new(self._uri_secret, message, "sha256").hexdigest()
        return OUTBOX_URI_PREFIX + token

    async def enqueue(self, draft: AnnouncementDraft, posted_by: ClientId) -> OutboxItem:
        """Queue an announcement for `draft.target`, stamped tainted, durable before it is visible.

        Raises:
            OutboxFullError: The target's queue is at `MAX_OUTBOX_DEPTH`; nothing was queued.
            OutboxStoreError: The item could not be made durable; nothing was queued.
        """
        async with self._lock:
            # Housekeeping comes first, so that the put is the LAST wait: a caller that gives up
            # on a slow sweep has then queued nothing, and nothing is queued without its answer.
            await self._sweep()
            now = self._clock.now()
            if len(self._waiting(draft.target, now)) >= MAX_OUTBOX_DEPTH:
                raise OutboxFullError("the target's outbox is full")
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
            await self._store_call(StoreOperation.PUT, self._store.put(item))
            self._items[item.item_id] = item
            self._telemetry.event(
                LogEvent.OUTBOX_QUEUED, priority=item.priority, tainted=True, ttl_s=draft.ttl_s
            )
            self._count(OutboxEvent.QUEUED, 1)
            self._report_depth({item.client_id})
            return item

    async def read(self, uri: str, reader: ClientId) -> tuple[OutboxItem, ...]:
        """Return the reader's unexpired items, HIGH priority first, then oldest first.

        Raises:
            OutboxAccessError: The URI is not the authenticated reader's own, whatever else it is.
        """
        offered = uri.encode("utf-8", "surrogatepass")
        if not hmac.compare_digest(offered, self.uri_for(reader).encode("ascii")):
            raise OutboxAccessError("no such outbox")
        async with self._lock:
            await self._sweep()
            waiting = self._waiting(reader, self._clock.now())
            # A node re-reads until it has acknowledged; an item counts as delivered only once.
            fresh = [item for item in waiting if item.item_id not in self._delivered]
            if fresh:
                self._delivered.update(item.item_id for item in fresh)
                tainted = any(item.tainted for item in fresh)
                self._telemetry.event(LogEvent.OUTBOX_DELIVERED, items=len(fresh), tainted=tainted)
                self._count(OutboxEvent.DELIVERED, len(fresh))
            return tuple(waiting)

    async def acknowledge(self, reader: ClientId, ack: OutboxAck) -> OutboxItem | None:
        """Remove the reader's own item and return it; None when the reader has no such item.

        Raises:
            OutboxStoreError: The removal could not be made durable; the item still waits.
        """
        async with self._lock:
            item = self._items.get(ack.item_id)
            if item is None or item.client_id != reader:
                return None
            await self._store_call(StoreOperation.DISCARD, self._store.discard(item.item_id))
            self._forget(item)
            self._telemetry.event(LogEvent.OUTBOX_ACKED, result=ack.result)
            self._count(OutboxEvent.ACKED, 1)
            self._report_depth({reader})
            return item

    def _waiting(self, client_id: ClientId, now: datetime) -> list[OutboxItem]:
        """Return what a read would deliver now, in its order, and never more than the cap."""
        mine = (item for item in self._items.values() if item.client_id == client_id)
        waiting = [item for item in mine if not item.is_expired(now)]
        waiting.sort(key=lambda i: (i.priority is not OutboxPriority.HIGH, i.created_at))
        return waiting[:MAX_OUTBOX_DEPTH]

    async def _sweep(self) -> None:
        """Forget durably what no read will deliver any more: expired, or past the cap."""
        now = self._clock.now()
        clients = {item.client_id for item in self._items.values()}
        wanted = {item.item_id for client in clients for item in self._waiting(client, now)}
        gone: list[OutboxItem] = []
        for item in [item for item in self._items.values() if item.item_id not in wanted]:
            try:
                await self._store_call(StoreOperation.DISCARD, self._store.discard(item.item_id))
            except OutboxStoreError:
                break  # Already logged. It stays invisible, and the next sweep tries again.
            self._forget(item)
            gone.append(item)
        if gone:
            # Housekeeping for every client: the line must not borrow this caller's identifiers.
            expired = LogEvent.OUTBOX_EXPIRED
            contextvars.Context().run(self._telemetry.event, expired, items=len(gone))
            self._count(OutboxEvent.EXPIRED, len(gone))
            self._report_depth({item.client_id for item in gone})

    def _forget(self, item: OutboxItem) -> None:
        del self._items[item.item_id]
        self._delivered.discard(item.item_id)

    def _count(self, event: OutboxEvent, items: int) -> None:
        self._telemetry.count(MetricName.OUTBOX_ITEMS, items, event=event)

    def _report_depth(self, client_ids: set[ClientId]) -> None:
        now = self._clock.now()
        for client_id in sorted(client_ids):
            depth = len(self._waiting(client_id, now))
            self._telemetry.gauge(MetricName.OUTBOX_DEPTH, depth, client_id=client_id)

    async def _store_call[T](self, op: StoreOperation, work: Awaitable[T]) -> T:
        try:
            return await wait_at_most(self._clock, work, STORE_TIMEOUT_S)
        except (OutboxStoreError, TimeoutError) as error:
            kind = type(error.__cause__ or error).__name__
            self._telemetry.event(LogEvent.OUTBOX_STORE_FAILED, operation=op, error_type=kind)
            if isinstance(error, OutboxStoreError):
                raise
            raise OutboxStoreError("the outbox store did not answer in time") from error


def _write_durably(path: Path, how: int, data: bytes) -> None:
    """Write `data` to a file for its owner only, and return once the bytes are on the disk."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | how, _OWNER_ONLY)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _encode(record: dict[str, Any]) -> bytes:
    # Pure ASCII with every control character escaped, so one record is exactly one line.
    return b"\n" + json.dumps(record, separators=(",", ":")).encode("ascii")


def _put_line(item: OutboxItem) -> bytes:
    times = {"created_at": item.created_at.isoformat(), "expires_at": item.expires_at.isoformat()}
    return _encode({"op": _PUT, "item": asdict(item) | times})


def _discard_line(item_id: OutboxItemId) -> bytes:
    return _encode({"op": _DISCARD, "item_id": item_id})


def _replay(lines: Iterable[bytes]) -> tuple[dict[OutboxItemId, OutboxItem], int]:
    """Return the items still stored after every line was applied, and how many were unreadable."""
    live: dict[OutboxItemId, OutboxItem] = {}
    unreadable = 0
    for line in lines:
        try:
            record = json.loads(line)
            if record["op"] == _PUT:
                item = _item_from_json(record["item"])
                live[item.item_id] = item
            elif record["op"] == _DISCARD:
                live.pop(OutboxItemId(_text(record["item_id"])), None)
            else:
                unreadable += 1
        except (ValueError, KeyError, TypeError, RecursionError):  # brackets nested too deep
            unreadable += 1
    return live, unreadable


def _item_from_json(raw: object) -> OutboxItem:
    if not isinstance(raw, dict):
        raise TypeError("a stored item is a JSON object")
    fields = cast("dict[str, Any]", raw)
    return OutboxItem(
        item_id=OutboxItemId(_text(fields["item_id"])),
        client_id=ClientId(_text(fields["client_id"])),
        text=_text(fields["text"]),
        priority=OutboxPriority(fields["priority"]),
        created_at=_moment(fields["created_at"]),
        expires_at=_moment(fields["expires_at"]),
        # Fail closed: only an explicit `false` is untainted, and `Outbox.load` overrules that.
        tainted=fields.get("tainted") is not False,
        posted_by=ClientId(_text(fields["posted_by"])),
    )


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("expected a non-empty string")
    return value


def _moment(value: object) -> datetime:
    moment = datetime.fromisoformat(_text(value))
    if moment.tzinfo is None:
        raise ValueError("a stored time must carry its UTC offset")
    return moment

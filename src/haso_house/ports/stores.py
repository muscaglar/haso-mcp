"""Storage ports: the audit trail, the outbox store and its cue, the key source, the queue.

Each has a durable implementation in the core (`haso_house.audit`, `haso_house.outbox`,
`haso_house.keys`) and an in-memory double in `haso_house.testing`. The ONE way a caller writes to
the audit trail without hanging on it (`record_within`, `record_all_within`) lives beside its port.
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from haso_house.domain import (
    AnnouncementDraft,
    AuditKind,
    AuditRecord,
    ClientId,
    ClientsDocument,
    HasoError,
    OutboxAck,
    OutboxItem,
    OutboxItemId,
)
from haso_house.ports.clock import Clock, wait_at_most
from haso_house.ports.telemetry import LogEvent, Telemetry
from haso_house.ports.telemetry_metrics import MetricName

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


# ------------------------------------------------------------------------------------------------
# Writing to the audit trail without hanging on it: one bounded wait, one report of a lost record.
# ------------------------------------------------------------------------------------------------

AUDIT_WRITE_LIMIT_S = 2.0
"""How long a caller waits for the audit sink, for all it writes, before it answers anyway."""


async def record_within(
    sink: AuditSink,
    record: AuditRecord,
    clock: Clock,
    telemetry: Telemetry,
    limit_s: float = AUDIT_WRITE_LIMIT_S,
) -> bool:
    """Write one record within `limit_s`; False: it is NOT on the trail. Only cancellation rises.

    A sink that raises `AuditWriteError` has logged and counted the failure itself, so nothing is
    reported again. A wait that ran out (the record may still land: a worker thread cannot be
    cancelled) and an error the port does not declare are reported here, once, as
    `audit.write.failed` with the error's class name: a message could quote the record.
    """
    try:
        return await wait_at_most(clock, _written(sink, record, telemetry), limit_s)
    except TimeoutError:
        _report_lost(telemetry, record.kind, TimeoutError.__name__)
        return False


@dataclass(frozen=True, slots=True)
class Outgoing[KeyT: Hashable]:
    """A record on its way to the audit trail.

    Attributes:
        record: What to write.
        key: The tally `record.count` was taken from, and goes back to when the write does not
            complete. None for a record that stands for itself only.
    """

    record: AuditRecord
    key: KeyT | None = None


@dataclass(slots=True)
class _Tally:
    """The identical records of one key since one of them was last attempted.

    Attributes:
        opened: `Clock.monotonic()` of that attempt; the window runs from here.
        pending: The latest record that is not on the trail yet, or None.
        suppressed: How many records `pending` stands for.
    """

    opened: float
    pending: AuditRecord | None = None
    suppressed: int = 0


class AuditCoalescer[KeyT: Hashable]:
    """Turns a burst of identical records into one audit record a window, carrying `count`.

    The first record of a key is handed over at once, so the trail shows when the burst began.
    Later ones inside the window are only tallied; the tally is handed over, with its count, by
    the first such record after the window or by `due`, whichever comes first, and describes the
    latest of them. A count leaves its tally for good only when its record reached the trail
    (`put_back` otherwise), and a failed attempt still opens a new window, so a sink in trouble
    sees one attempt a window per key. Bounded by the caller's keys; a window that closes empty is
    forgotten.
    """

    def __init__(self, window_s: float) -> None:
        self._window_s = window_s
        self._tallies: dict[KeyT, _Tally] = {}

    def offer(self, key: KeyT, record: AuditRecord, now: float) -> Outgoing[KeyT] | None:
        """Return the record to write for this one, or None when it was only tallied."""
        tally = self._tallies.get(key)
        if tally is None or now - tally.opened >= self._window_s:
            carried = 0 if tally is None else tally.suppressed
            self._tallies[key] = _Tally(opened=now)
            return Outgoing(replace(record, count=carried + 1), key)
        tally.pending = record
        tally.suppressed += 1
        return None

    def due(self, now: float, *, even_open: bool = False) -> list[Outgoing[KeyT]]:
        """Hand over the tallies of closed windows (`even_open`: of all); forget the empty ones."""
        outgoing: list[Outgoing[KeyT]] = []
        for key, tally in list(self._tallies.items()):
            if now - tally.opened < self._window_s and not even_open:
                continue
            del self._tallies[key]
            if tally.pending is not None:
                self._tallies[key] = _Tally(opened=now)
                outgoing.append(Outgoing(replace(tally.pending, count=tally.suppressed), key))
        return outgoing

    def put_back(self, lost: Outgoing[KeyT], now: float) -> None:
        """Take back a record that did not reach the trail: its count waits for the next one."""
        if lost.key is None:
            return
        tally = self._tallies.setdefault(lost.key, _Tally(opened=now))
        if tally.pending is None:  # otherwise a later record is waiting, and describes them all
            tally.pending = lost.record
        tally.suppressed += lost.record.count or 1


async def record_all_within[KeyT: Hashable](
    sink: AuditSink,
    outgoing: Sequence[Outgoing[KeyT]],
    coalescer: AuditCoalescer[KeyT],
    clock: Clock,
    telemetry: Telemetry,
    limit_s: float = AUDIT_WRITE_LIMIT_S,
) -> None:
    """Write the records in turn within ONE bounded wait, however many. Only cancellation rises.

    A count that does not reach the trail goes back to `coalescer`, however the writing ends: a
    failure, the wait running out or the caller hanging up. A write that was cut short may still
    reach a durable sink later; its count is then on record twice. The trail errs towards
    counting twice, never towards losing a count. Lost records are reported as `record_within`
    reports them; a wait that ran out is reported once, under the kind of the first record.
    """
    if not outgoing:
        return
    try:
        await wait_at_most(clock, _write_all(sink, outgoing, coalescer, clock, telemetry), limit_s)
    except TimeoutError:
        _report_lost(telemetry, outgoing[0].record.kind, TimeoutError.__name__)


async def _write_all[KeyT: Hashable](
    sink: AuditSink,
    outgoing: Sequence[Outgoing[KeyT]],
    coalescer: AuditCoalescer[KeyT],
    clock: Clock,
    telemetry: Telemetry,
) -> None:
    lost = list(outgoing)
    try:
        for item in outgoing:
            if await _written(sink, item.record, telemetry):
                lost.remove(item)
    finally:
        now = clock.monotonic()  # read afresh: the window of a lost count opens when it was lost
        for item in lost:
            coalescer.put_back(item, now)


async def _written(sink: AuditSink, record: AuditRecord, telemetry: Telemetry) -> bool:
    """Write one record, unbounded, and say whether it reached the trail."""
    try:
        await sink.record(record)
    except AuditWriteError:
        return False  # the sink has logged and counted its own failure
    except Exception as error:
        # The work the record describes is done, so no fault of a sink may replace its answer.
        _report_lost(telemetry, record.kind, type(error).__name__)
        return False
    return True


def _report_lost(telemetry: Telemetry, kind: AuditKind, error_type: str) -> None:
    telemetry.event(LogEvent.AUDIT_WRITE_FAILED, kind=kind, error_type=error_type)
    telemetry.count(MetricName.AUDIT_WRITE_FAILURES)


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

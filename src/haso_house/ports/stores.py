"""Storage ports: the audit trail, the outbox, the keys, the queue, and the agent scenes file.

The cue that tells nodes their tool list changed stands beside the outbox's own cue.

The ONE way a caller writes to the audit trail without hanging on it (`record_within`,
`record_all_within`) lives beside its port.
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from haso_house.domain import (
    AgentScene,
    AnnouncementDraft,
    AuditKind,
    AuditRecord,
    ClientId,
    ClientsDocument,
    HasoError,
    OutboxAck,
    OutboxItem,
    OutboxItemId,
    SceneId,
)
from haso_house.ports.clock import Clock, wait_at_most
from haso_house.ports.telemetry import LogEvent, Telemetry
from haso_house.ports.telemetry_fields import Token, fits
from haso_house.ports.telemetry_metrics import MetricName


class AuditWriteError(HasoError):
    """An audit record could not be made durable.

    A use case that cannot record a DECISION does not act: it answers `audit_unavailable`.
    """


class AuditReadError(HasoError):
    """The audit trail could not be read at all. An unreadable LINE is skipped, not an error."""


class AuditSink(Protocol):
    """The append-only audit trail (`haso_house.audit`)."""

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


AUDIT_WRITE_LIMIT_S = 2.0
"""How long a caller waits for the audit sink, for all it writes, before it answers anyway."""


async def record_within(
    sink: AuditSink,
    record: AuditRecord,
    clock: Clock,
    telemetry: Telemetry,
) -> bool:
    """Write one record within `AUDIT_WRITE_LIMIT_S`; False: it is NOT on the trail.

    Only cancellation rises. A loss the sink did not report itself is reported here, once, as
    `audit.write.failed`; a write that timed out may still land later.
    """
    try:
        return await wait_at_most(clock, _written(sink, record, telemetry), AUDIT_WRITE_LIMIT_S)
    except TimeoutError:
        _report_lost(telemetry, record.kind, TimeoutError.__name__)
        return False


@dataclass(frozen=True, slots=True)
class Outgoing[KeyT: Hashable]:
    """A record on its way to the audit trail.

    `key` is the tally `record.count` came from and returns to if the write does not complete;
    None for a record that stands for itself only.
    """

    record: AuditRecord
    key: KeyT | None = None


@dataclass(slots=True)
class _Tally:
    """The identical records of one key since one of them was last attempted.

    `opened` is the `Clock.monotonic()` of that attempt; `pending` is the latest record not yet on
    the trail, standing for `suppressed` records.
    """

    opened: float
    pending: AuditRecord | None = None
    suppressed: int = 0


class AuditCoalescer[KeyT: Hashable]:
    """Turns a burst of identical records into one audit record a window, carrying `count`.

    The first record of a key is handed over at once; later ones in the window are tallied and
    handed over as one, the latest, once the window has closed. A count leaves its tally only when
    its record reached the trail (`put_back` otherwise).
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
) -> None:
    """Write the records in turn within ONE wait of `AUDIT_WRITE_LIMIT_S`. Only cancellation rises.

    A count that does not reach the trail goes back to `coalescer`, however the writing ends, so
    the trail may count twice but never loses a count.
    """
    if not outgoing:
        return
    try:
        writing = _write_all(sink, outgoing, coalescer, clock, telemetry)
        await wait_at_most(clock, writing, AUDIT_WRITE_LIMIT_S)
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
    said = error_type if fits(error_type, Token) else "unknown_error"  # a sink's class is not ours
    telemetry.event(LogEvent.AUDIT_WRITE_FAILED, kind=kind, error_type=said)
    telemetry.count(MetricName.AUDIT_WRITE_FAILURES)


class OutboxStoreError(HasoError):
    """The outbox's durable store could not be read or written."""


class OutboxStore(Protocol):
    """Durable storage for queued announcements, so that a restart does not lose them.

    It stores and forgets; expiry, ownership and order belong to `haso_house.outbox`, its only
    caller. Every method raises `OutboxStoreError` when the store cannot be read or written.
    """

    async def load(self) -> tuple[OutboxItem, ...]:
        """Return every stored item that was not discarded, in the order it was put."""
        ...

    async def put(self, item: OutboxItem) -> None:
        """Store one item durably."""
        ...

    async def discard(self, item_id: OutboxItemId) -> None:
        """Forget one item. Discarding an unknown id is not an error."""
        ...


class KeySourceError(HasoError):
    """clients.yaml is missing, unreadable or invalid. The message never contains key material."""


class KeySource(Protocol):
    """Where the clients document comes from. Holds key HASHES only, never a key.

    Both methods raise `KeySourceError` when the document cannot be read or is invalid.
    """

    async def load(self) -> ClientsDocument:
        """Read and validate the whole document."""
        ...

    async def fingerprint(self) -> str:
        """Return a cheap token that changes whenever the document may have changed."""
        ...


class OutboxCue(Protocol):
    """A hint to a connected node that its outbox changed, so it need not wait for its next poll.

    Payload-free and best-effort: a lost cue costs latency, never an announcement.
    """

    async def cue(self, outbox_uri: str) -> None:
        """Tell whoever watches `outbox_uri` to fetch it again. Never raises."""
        ...


class OutboxAccessError(HasoError):
    """An outbox was addressed with a URI that is unknown or belongs to another client."""


class OutboxFullError(HasoError):
    """The target already has `MAX_OUTBOX_DEPTH` unexpired announcements waiting."""


class AnnouncementQueue(Protocol):
    """Per-client queue of announcements (`haso_house.outbox.Outbox`), durable via `OutboxStore`."""

    def uri_for(self, client_id: ClientId) -> str:
        """Return the client's outbox URI: unguessable, stable only for the life of the process."""
        ...

    async def enqueue(self, draft: AnnouncementDraft) -> OutboxItem:
        """Queue an announcement for `draft.target`, tainted as the draft says.

        Making the item durable is the LAST thing the call waits for: a caller that gives up
        earlier has queued nothing.

        Raises:
            OutboxFullError: The target's queue is at `MAX_OUTBOX_DEPTH`; nothing was queued.
            OutboxStoreError: The item could not be made durable; nothing was queued.
        """
        ...

    async def read(self, uri: str, reader: ClientId) -> tuple[OutboxItem, ...]:
        """Return the reader's unexpired items, HIGH priority first, then oldest first.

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


class SceneStoreError(HasoError):
    """The agent scenes file could not be read or written, or holds what is no scenes file."""


class AgentSceneStore(Protocol):
    """The agent scenes the server keeps (`haso_house.scene_store.JsonSceneStore`), in one file.

    The command line edits the same file, so every write reads it again first, under its lock:
    a scene deleted meanwhile stays deleted. Every method raises `SceneStoreError` when the file
    cannot be read or written, or is not a scenes file; nothing was written then.
    """

    async def fingerprint(self) -> str:
        """Return a cheap token that changes whenever the file may have changed."""
        ...

    async def load(self) -> tuple[AgentScene, ...]:
        """Return every scene, in the file's order; none when there is no file yet."""
        ...

    async def save(
        self, scene: AgentScene, most: int
    ) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        """Keep `scene` in place of the one of its name; return every scene, and the one replaced.

        The replaced scene's id stays the scene's id.

        Raises:
            SceneLimitError: It is a new scene and `most` are kept already; nothing was written.
        """
        ...

    async def delete(self, scene_id: SceneId) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        """Forget one scene; return every scene left, and the one forgotten (None: no such id)."""
        ...


class ToolsCue(Protocol):
    """A hint to every node that listens: its tool list changed, so read `tools/list` again.

    Payload-free and best-effort, as `OutboxCue` is: what `run_scene` names, after a scene was
    saved or deleted.
    """

    async def tools_changed(self) -> None:
        """Tell every node that listens to list the tools again. Never raises."""
        ...

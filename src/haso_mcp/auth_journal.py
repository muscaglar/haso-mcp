"""The auth journal: every 401 and 403, classified, logged, counted and audited in ONE place.

Several layers can turn a caller away (the SDK's bearer backend, its scope check, the announce
hook), and none of them knows why in the terms an operator cares about. The gate sees every answer
and what the presented key turned out to be, so it hands both to this module, which alone decides
which of the five reasons applies (`classify`) and reports it (`AuthJournal`).

Every failure is logged and counted. The audit trail has to stay useful under a flood, so
identical failures are coalesced: the first of a window is recorded at once, repeats inside the
window are only tallied, and the tally is recorded, with its `count`, by the first such failure
after the window or by the next answer the gate observes. A count leaves its tally for good only
when its record reached the trail. The presented key never reaches this module: it works from a
`KeyCheck`, which holds no key material.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from haso_house.domain.audit import AuditEvent, AuditKind, AuditRecord
from haso_house.domain.client_keys import KeyCheck, KeyStatus
from haso_house.domain.clients import Client
from haso_house.domain.entry_points import Mount
from haso_house.domain.ids import ClientId
from haso_house.ports.clock import Clock
from haso_house.ports.stores import AuditSink, AuditWriteError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import AuthFailure
from haso_house.ports.telemetry_metrics import MetricName

UNAUTHORIZED = 401
FORBIDDEN = 403

AUDIT_WRITE_LIMIT_S = 2.0
"""How long ONE report waits for the audit sink, for all it writes, before it gives up."""

_AUDIT_EVENTS: Mapping[AuthFailure, AuditEvent] = MappingProxyType(
    {
        AuthFailure.MISSING: AuditEvent.MISSING_KEY,
        AuthFailure.UNKNOWN_KEY: AuditEvent.UNKNOWN_KEY,
        AuthFailure.EXPIRED_KEY: AuditEvent.EXPIRED_KEY,
        AuthFailure.SUSPENDED: AuditEvent.SUSPENDED,
        AuthFailure.WRONG_MOUNT: AuditEvent.WRONG_MOUNT,
    }
)
"""The audit trail's word for each failure. Complete: a test asserts every failure is here."""

type _TallyKey = tuple[Mount, AuditEvent, ClientId | None]


def classify(status: int, presented: bool, check: KeyCheck | None) -> AuthFailure | None:
    """Say why a request was answered `status`; None when that is not an authentication failure.

    The state of the key decides first: no bearer key is `missing`, a key no client has (or one
    nothing vouches for) is `unknown_key`, a key past its lifetime is `expired_key`. The status
    only matters for a VALID key. Its 403 is `suspended` when the client is, otherwise
    `wrong_mount`. Its 401 means the verifier behind the gate no longer accepted it (a reload of
    clients.yaml between the two checks), which is what `unknown_key` says.

    The catalogue has five words, so EVERY other 403 of a valid key reads `wrong_mount`, also one
    that is not about the mount at all: the SDK answers 403 to an `Origin` it does not accept.

    Args:
        status: The HTTP status the application answered with.
        presented: Whether the request carried a bearer key at all.
        check: What the client directory made of that key; None when there was nothing to check.
    """
    if status not in (UNAUTHORIZED, FORBIDDEN):
        return None
    if not presented:
        return AuthFailure.MISSING
    if check is None or check.client is None or check.status is not KeyStatus.VALID:
        expired = check is not None and check.status is KeyStatus.EXPIRED
        return AuthFailure.EXPIRED_KEY if expired else AuthFailure.UNKNOWN_KEY
    if status == UNAUTHORIZED:
        return AuthFailure.UNKNOWN_KEY
    return AuthFailure.SUSPENDED if check.client.suspended else AuthFailure.WRONG_MOUNT


@dataclass(slots=True)
class _Tally:
    """The failures of one kind since a record of that kind was last attempted.

    Attributes:
        opened: `Clock.monotonic()` of that attempt; the window runs from here.
        pending: The latest failure that is not on record yet, or None.
        suppressed: How many failures `pending` stands for.
    """

    opened: float
    pending: AuditRecord | None = None
    suppressed: int = 0


@dataclass(frozen=True, slots=True)
class _Outgoing:
    """A record on its way to the audit trail, and the tally its `count` was taken from."""

    key: _TallyKey
    record: AuditRecord


class _FailureCoalescer:
    """Turns a burst of identical failures into one audit record a window, carrying `count`.

    Failures are identical when mount, reason and recognised client agree; client ids come from
    clients.yaml, so the table stays small. A record that stands for several failures describes
    the latest of them. A count leaves its tally for good only when its record reached the trail
    (`put_back` otherwise), and a failed attempt still opens a new window, so a sink in trouble
    sees one attempt a window per key, not one per failure.
    """

    def __init__(self, window_s: float) -> None:
        self._window_s = window_s
        self._tallies: dict[_TallyKey, _Tally] = {}

    def offer(self, key: _TallyKey, record: AuditRecord, now: float) -> _Outgoing | None:
        """Return the record to write for this failure, or None when it was only tallied."""
        tally = self._tallies.get(key)
        if tally is None or now - tally.opened >= self._window_s:
            carried = 0 if tally is None else tally.suppressed
            self._tallies[key] = _Tally(opened=now)
            return _Outgoing(key, replace(record, count=carried + 1))
        tally.pending = record
        tally.suppressed += 1
        return None

    def due(self, now: float, *, even_open: bool = False) -> list[_Outgoing]:
        """Hand over the tallies of closed windows (`even_open`: of all); forget the empty ones."""
        outgoing: list[_Outgoing] = []
        for key, tally in list(self._tallies.items()):
            if now - tally.opened < self._window_s and not even_open:
                continue
            del self._tallies[key]
            if tally.pending is not None:
                self._tallies[key] = _Tally(opened=now)
                outgoing.append(_Outgoing(key, replace(tally.pending, count=tally.suppressed)))
        return outgoing

    def put_back(self, lost: _Outgoing, now: float) -> None:
        """Take back a record that did not reach the trail: its count waits for the next one."""
        tally = self._tallies.setdefault(lost.key, _Tally(opened=now))
        if tally.pending is None:  # otherwise a later failure is waiting, and describes them all
            tally.pending = lost.record
        tally.suppressed += lost.record.count or 1


class AuthJournal:
    """Reports authentication failures: a log line and a counter each, and a coalesced audit trail.

    The response has already been sent when the journal hears of a failure, so nothing here can
    change it and nothing here raises, whatever the sink does: a record that cannot be written
    now gives its count back to its tally, for the next record of that kind to carry. At most
    one record per mount, reason and client is written in `coalesce_s`.
    """

    def __init__(
        self, audit: AuditSink, clock: Clock, telemetry: Telemetry, *, coalesce_s: float = 60.0
    ) -> None:
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry
        self._tallies = _FailureCoalescer(coalesce_s)

    async def observe(
        self, mount: Mount | None, status: int, presented: bool, check: KeyCheck | None
    ) -> AuthFailure | None:
        """Take note of one answer the application gave; report it when it is an auth failure.

        This is what the gate calls, for EVERY answer: an answer that is no failure still gives
        overdue tallies the chance to be written, so a burst that stops is on record as soon as
        anybody talks to the server again. A path outside the mounts authenticates nobody, so
        its answers are never failures. Returns the failure it reported, if any. Never raises.
        """
        failure = classify(status, presented, check)
        if mount is None or failure is None:
            await self._put_on_record(self._tallies.due(self._clock.monotonic()))
            return None
        await self.report(mount, failure, None if check is None else check.client)
        return failure

    async def report(self, mount: Mount, failure: AuthFailure, client: Client | None) -> None:
        """Log, count and audit one classified failure. Never raises.

        The log line and the counter come first and are synchronous, so they exist for every
        failure whatever becomes of the audit record. The failure's own record is written ahead
        of any overdue tally: when the sink is slow, it is the one to get through. `client` is
        the owner of the presented key when the key was recognised.
        """
        self._telemetry.event(LogEvent.AUTH_FAILED, mount=mount, failure=failure)
        self._telemetry.count(MetricName.AUTH_FAILURES, mount=mount, failure=failure)
        event = _AUDIT_EVENTS[failure]
        record = AuditRecord(
            at=self._clock.now(),
            kind=AuditKind.AUTH,
            event=event,
            client_id=None if client is None else client.client_id,
            client_kind=None if client is None else client.kind,
        )
        now = self._clock.monotonic()
        own = self._tallies.offer((mount, event, record.client_id), record, now)
        overdue = self._tallies.due(now)
        await self._put_on_record(overdue if own is None else [own, *overdue])

    async def flush(self) -> None:
        """Write every tally that is still waiting, without waiting for its window. Never raises.

        For shutdown: without it the repeats of the last minute would be in the log and the
        metrics but missing from the audit trail's counts.
        """
        await self._put_on_record(self._tallies.due(self._clock.monotonic(), even_open=True))

    async def _put_on_record(self, outgoing: list[_Outgoing]) -> None:
        """Write the records within ONE bounded wait, however many there are."""
        if not outgoing:
            return
        try:
            await _at_most(self._clock, self._write_all(outgoing), AUDIT_WRITE_LIMIT_S)
        except TimeoutError:
            # A sink that hangs reports nothing itself, so this is the only trace of the delay.
            self._write_failed(TimeoutError.__name__)

    async def _write_all(self, outgoing: list[_Outgoing]) -> None:
        """Write the records in turn. A count that does not reach the trail goes back.

        That holds however the writing ends: a failure, the wait running out or the request
        being cancelled (both arrive here as cancellation). A write that was cut short may still
        reach a durable sink later; its count is then on record twice. The trail errs towards
        counting a failure twice, never towards losing it.
        """
        lost = list(outgoing)
        try:
            for item in outgoing:
                if await self._written(item.record):
                    lost.remove(item)
        finally:
            now = self._clock.monotonic()
            for item in lost:
                self._tallies.put_back(item, now)

    async def _written(self, record: AuditRecord) -> bool:
        """Write one record and say whether it reached the trail. Only cancellation rises."""
        try:
            await self._audit.record(record)
        except AuditWriteError:
            # Not reported again: the sink logged and counted `audit.write.failed` itself.
            return False
        except Exception as error:
            # The answer was sent long ago; no fault of a sink may become the request's fault.
            # Reported by type only: an error message could quote the record.
            self._write_failed(type(error).__name__)
            return False
        return True

    def _write_failed(self, error: str) -> None:
        """Report, by class name, a lost AUTH write that the sink itself cannot have reported."""
        self._telemetry.event(LogEvent.AUDIT_WRITE_FAILED, kind=AuditKind.AUTH, error_type=error)
        self._telemetry.count(MetricName.AUDIT_WRITE_FAILURES)


async def _at_most(clock: Clock, work: Awaitable[None], seconds: float) -> None:
    """Await `work` for no longer than `seconds` on `clock`; nothing is left running afterwards.

    The same semantics as `haso_house.clock.wait_at_most`, which the layer contract keeps out of
    this package's reach.

    Raises:
        TimeoutError: `seconds` passed first. `work` was cancelled.
    """
    job = asyncio.ensure_future(work)
    timer = asyncio.ensure_future(clock.sleep(seconds))
    try:
        await asyncio.wait({job, timer}, return_when=asyncio.FIRST_COMPLETED)
        if not job.done():
            raise TimeoutError(f"no result within {seconds} s")
        job.result()
    finally:
        for task in (job, timer):
            task.cancel()
        await asyncio.gather(job, timer, return_exceptions=True)

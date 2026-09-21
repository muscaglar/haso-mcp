"""The call guard: the one place where a call is admitted and where it is accounted for.

Every use case begins with `Admission.admit` and ends with `Admission.conclude`, on every path, so
the access rules (suspension, client kind, scope, rate limit) and the accounting (the TOOL_CALL
audit record, the `tool.call.finished` log line, the call metrics) exist exactly once. Tools, the
context and outbox resources and the announce hook all pass through the same table,
`ENTRY_POINTS`.

Actuation fails closed on the audit trail, so the trail must stay writable under abuse. Two things
therefore never flood it. A successful 30-second poll writes no record at all. And the refusals
admission itself gives (`rate_limited`, `client_suspended`, `scope_missing`) cost the caller no
token, so nothing else bounds how often a loop can earn one: they become one record a minute per
client, bucket and reason, carrying a `count`. Metrics and the log line still see every call.
What a person said goes into the audit record under the retention rule of `audit_text` and
nowhere else.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from haso_house.clock import wait_at_most
from haso_house.domain.audit import AuditKind, AuditRecord, audit_text
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import ENTRY_POINTS, RateBucket, serves
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.client_state import RateLimiter
from haso_house.ports.clock import Clock
from haso_house.ports.stores import AuditSink, AuditWriteError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName

COALESCE_WINDOW_S = 60.0
"""At most one record per client, bucket and coalesced reason is written in this time."""

COALESCED_REASONS = frozenset(
    {ReasonCode.RATE_LIMITED, ReasonCode.CLIENT_SUSPENDED, ReasonCode.SCOPE_MISSING}
)
"""The refusals `admit` and `charge` give: free to earn, so their records are coalesced."""

AUDIT_WRITE_LIMIT_S = 2.0
"""How long ONE `conclude` waits for the audit sink, for all it writes, before it answers anyway."""

_MS_PER_S = 1000.0

type _TallyKey = tuple[ClientId, RateBucket, ReasonCode]


@dataclass(slots=True)
class _Tally:
    """The identical refusals of one client since a record of them was last attempted.

    Attributes:
        opened: `Clock.monotonic()` of that attempt; the window runs from here.
        pending: The latest refusal that is not on record yet, or None.
        suppressed: How many refusals `pending` stands for.
    """

    opened: float
    pending: AuditRecord | None = None
    suppressed: int = 0


@dataclass(frozen=True, slots=True)
class _Outgoing:
    """A record on its way to the audit trail.

    Attributes:
        record: What to write.
        key: The tally `record.count` was taken from, and goes back to when the write does not
            complete. None for a record that stands for its own call only.
    """

    record: AuditRecord
    key: _TallyKey | None = None


class _RefusalCoalescer:
    """Turns a burst of identical refusals into one audit record a window, carrying `count`.

    The first refusal is recorded at once, so the trail shows when it began. Later ones inside
    the window are only tallied; the tally is recorded, with its count, by the first such refusal
    after the window or by `due`, whichever comes first. A record that stands for several
    refusals describes the latest of them. A count leaves the tally for good only when its record
    reached the trail (`put_back` otherwise), and a failed attempt still opens a new window, so a
    sink in trouble sees one attempt a window per key, not one per refusal. Bounded by clients
    times buckets times reasons; a window that closes empty is forgotten.
    """

    def __init__(self, window_s: float) -> None:
        self._window_s = window_s
        self._tallies: dict[_TallyKey, _Tally] = {}

    def offer(self, key: _TallyKey, record: AuditRecord, now: float) -> AuditRecord | None:
        """Return the record to write for this refusal, or None when it was only tallied."""
        tally = self._tallies.get(key)
        if tally is None or now - tally.opened >= self._window_s:
            carried = 0 if tally is None else tally.suppressed
            self._tallies[key] = _Tally(opened=now)
            return replace(record, count=carried + 1)
        tally.pending = record
        tally.suppressed += 1
        return None

    def due(self, now: float) -> list[_Outgoing]:
        """Hand over the tallies whose window has closed, each as one record with its `count`."""
        outgoing: list[_Outgoing] = []
        for key, tally in list(self._tallies.items()):
            if now - tally.opened < self._window_s:
                continue
            del self._tallies[key]
            if tally.pending is not None:
                self._tallies[key] = _Tally(opened=now)
                outgoing.append(_Outgoing(replace(tally.pending, count=tally.suppressed), key))
        return outgoing

    def put_back(self, key: _TallyKey, record: AuditRecord, now: float) -> None:
        """Take back a record that did not reach the trail: its count waits for the next one."""
        tally = self._tallies.setdefault(key, _Tally(opened=now))
        if tally.pending is None:  # otherwise a later refusal is waiting, and describes them all
            tally.pending = record
        tally.suppressed += record.count or 1


class Admission:
    """The `CallGuard`: admission before a use case does any work, accounting once it has an answer.

    It receives the rate limiter as a port and knows no concrete core module.
    """

    def __init__(
        self, limiter: RateLimiter, audit: AuditSink, clock: Clock, telemetry: Telemetry
    ) -> None:
        """Create the guard.

        Args:
            limiter: The per-client token buckets a call is charged to.
            audit: Where TOOL_CALL records go.
            clock: Wall time for records, monotonic time for durations and coalescing.
            telemetry: Where the call metrics and `tool.call.finished` are reported.
        """
        self._limiter = limiter
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry
        self._refusals = _RefusalCoalescer(COALESCE_WINDOW_S)

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        """Return None to proceed, or the refusal to answer with.

        Checked in this order: suspension, then the client's kind and scope, then (only when
        `charge` is True) the rate bucket. A caller that is turned away never costs a token.
        """
        spec = ENTRY_POINTS[ctx.tool]
        client = ctx.client
        if client.suspended:
            return ToolEnvelope.because(ReasonCode.CLIENT_SUSPENDED)
        # The kind is checked on its own, although today no client can hold a scope of another
        # kind: this check is the one that counts, and must not lean on how clients are parsed.
        if not serves(spec.mount, client.kind) or not client.has_scope(spec.scope):
            return ToolEnvelope.because(ReasonCode.SCOPE_MISSING)
        return self.charge(ctx) if charge else None

    def charge(self, ctx: CallContext) -> ToolEnvelope | None:
        """Take one token from the call's bucket; an empty bucket is answered `rate_limited`."""
        retry_after_s = self._limiter.try_acquire(ctx.client, ENTRY_POINTS[ctx.tool].bucket)
        if retry_after_s <= 0.0:
            return None
        return ToolEnvelope.because(
            ReasonCode.RATE_LIMITED, detail={"retry_after_s": retry_after_s}
        )

    async def conclude(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        started: float,
        *,
        tainted: bool | None = None,
        text: str | None = None,
    ) -> ToolEnvelope:
        """Account for a finished call and return `envelope` unchanged. Never raises.

        The metrics and the log line come first and are synchronous, so they exist even when the
        caller hangs up while the audit trail is being written. All the writing of one call
        shares ONE bounded wait, however many overdue tallies it found.
        """
        now = self._clock.monotonic()
        self._report(ctx, envelope, max(0.0, now - started))
        record = self._record_of(ctx, envelope, tainted=tainted, text=text)
        outgoing = self._to_write(ctx, record, now)
        if outgoing:
            try:
                await wait_at_most(self._clock, self._write_all(outgoing, now), AUDIT_WRITE_LIMIT_S)
            except TimeoutError:
                # A sink that hangs reports nothing itself. What it was given may still reach the
                # disk later (a worker thread cannot be cancelled): late, not necessarily lost.
                self._write_failed(TimeoutError.__name__)
        return envelope

    def _report(self, ctx: CallContext, envelope: ToolEnvelope, duration_s: float) -> None:
        """Count and log the call. Client, tool and request are bound context, not fields."""
        kind = ctx.client.kind
        self._telemetry.count(
            MetricName.TOOL_CALLS, tool=ctx.tool, status=envelope.status, client_kind=kind
        )
        self._telemetry.observe(MetricName.TOOL_CALL_DURATION, duration_s, tool=ctx.tool)
        if envelope.status is EnvelopeStatus.REFUSED:
            self._telemetry.count(MetricName.TOOL_REFUSALS, tool=ctx.tool, reason=envelope.reason)
        self._telemetry.event(
            LogEvent.TOOL_CALL_FINISHED,
            status=envelope.status,
            reason=envelope.reason,
            duration_ms=round(duration_s * _MS_PER_S, 3),
            contract=envelope.contract,
        )

    def _to_write(self, ctx: CallContext, record: AuditRecord, now: float) -> list[_Outgoing]:
        """Decide what this call adds to the audit trail: nothing, its record, overdue tallies.

        The call's own record comes first: when the sink is slow, it is the one to get through.
        """
        spec = ENTRY_POINTS[ctx.tool]
        reason = record.reason
        own: list[_Outgoing] = []
        if spec.audited or record.status is not EnvelopeStatus.OK:
            if reason is None or reason not in COALESCED_REASONS:
                own = [_Outgoing(record)]
            else:
                key = (ctx.client.client_id, spec.bucket, reason)
                counted = self._refusals.offer(key, record, now)
                own = [] if counted is None else [_Outgoing(counted, key)]
        return [*own, *self._refusals.due(now)]

    def _record_of(
        self, ctx: CallContext, envelope: ToolEnvelope, *, tainted: bool | None, text: str | None
    ) -> AuditRecord:
        """Build the TOOL_CALL record. `tainted` is the server's view, exactly as it was given."""
        stored_text, digest = (None, None) if text is None else audit_text(text, envelope.status)
        return AuditRecord(
            at=self._clock.now(),
            kind=AuditKind.TOOL_CALL,
            request_id=ctx.request_id,
            client_id=ctx.client.client_id,
            client_kind=ctx.client.kind,
            session_id=ctx.claims.session_id,
            tool=ctx.tool,
            status=envelope.status,
            reason=envelope.reason,
            tainted=tainted,
            wake_word=ctx.claims.wake_word,
            text=stored_text,
            text_digest=digest,
        )

    async def _write_all(self, outgoing: list[_Outgoing], now: float) -> None:
        """Write the records in turn. A count that does not reach the trail goes back.

        That holds however the writing ends: a failure, the wait running out or the caller
        hanging up (both arrive here as cancellation). A write that was cut short may still
        reach a durable sink later, whose worker thread cannot be cancelled; its count is then
        on record twice. The trail errs towards counting a refusal twice, never towards losing it.
        """
        lost = list(outgoing)
        try:
            for item in outgoing:
                if await self._written(item.record):
                    lost.remove(item)
        finally:
            for item in lost:
                if item.key is not None:
                    self._refusals.put_back(item.key, item.record, now)

    async def _written(self, record: AuditRecord) -> bool:
        """Write one record and say whether it reached the trail. Only cancellation rises."""
        try:
            await self._audit.record(record)
        except AuditWriteError:
            # Deliberately not reported again: the durable sink has logged `audit.write.failed`
            # and counted the failure itself. The call was served, and its answer stands.
            return False
        except Exception as error:
            # The call may already have changed the house, so no fault of a sink may replace its
            # answer. Reported by type only: an error message could quote the record.
            self._write_failed(type(error).__name__)
            return False
        return True

    def _write_failed(self, error_type: str) -> None:
        """Report a lost TOOL_CALL write that the sink itself cannot have reported."""
        self._telemetry.event(
            LogEvent.AUDIT_WRITE_FAILED, kind=AuditKind.TOOL_CALL, error_type=error_type
        )
        self._telemetry.count(MetricName.AUDIT_WRITE_FAILURES)

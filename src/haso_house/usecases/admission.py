"""The call guard: the one place where a call is admitted and where it is accounted for.

Every use case begins with `Admission.admit` and ends with `Admission.conclude`, on every path that
answers; a crash is reported by the adapter as `tool.call.crashed` and counted in
`haso_error_events_total`.
Actuation fails closed on the audit trail, so refusals that cost the caller nothing are coalesced.
"""

from __future__ import annotations

from haso_house.domain import (
    ENTRY_POINTS,
    AuditKind,
    AuditRecord,
    CallContext,
    ClientId,
    EnvelopeStatus,
    RateBucket,
    ReasonCode,
    ToolEnvelope,
    audit_text,
    door_refusal,
)
from haso_house.ports import (
    AuditCoalescer,
    AuditSink,
    Clock,
    LogEvent,
    MetricName,
    Outgoing,
    RateLimiter,
    Telemetry,
    record_all_within,
)

COALESCE_WINDOW_S = 60.0
"""At most one record per client, bucket and coalesced reason is written in this time."""

COALESCED_REASONS = frozenset(
    {ReasonCode.RATE_LIMITED, ReasonCode.CLIENT_SUSPENDED, ReasonCode.SCOPE_MISSING}
)
"""The refusals `admit` and `charge` give: free to earn, so their records are coalesced."""

_OF_A_CONFIRMATION = frozenset(
    {
        ReasonCode.CHALLENGE_UNKNOWN,
        ReasonCode.CHALLENGE_EXPIRED,
        ReasonCode.CHALLENGE_MISMATCH,
        ReasonCode.CHALLENGE_ROUNDS_EXCEEDED,
        ReasonCode.CHALLENGE_MINT_LIMITED,
        ReasonCode.CONFIRMATION_DECLINED,
        ReasonCode.CONFIRMATION_UNSUPPORTED,
        ReasonCode.POLICY_CHANGED,
        ReasonCode.WITNESS_UNAVAILABLE,
    }
)
"""The refusals `/metrics` gives no reason for. The page takes no key, and when somebody said no,
or let a question go by, is when somebody was there. Those that ask nobody are among them, so that
`none` is not another word for a no."""

_MS_PER_S = 1000.0

type _TallyKey = tuple[ClientId, RateBucket, ReasonCode]


class Admission:
    """The `CallGuard`: admits a call before any work, and accounts for it once it is answered."""

    def __init__(
        self, limiter: RateLimiter, audit: AuditSink, clock: Clock, telemetry: Telemetry
    ) -> None:
        self._limiter = limiter
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry
        self._refusals = AuditCoalescer[_TallyKey](COALESCE_WINDOW_S)

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        """Return None to proceed, or the refusal to answer with.

        Checked in order: suspension, kind and scope, then (only when `charge`) the rate bucket.
        """
        refusal = door_refusal(ctx.client, ctx.tool)
        if refusal is not None:
            return ToolEnvelope.because(refusal)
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
        dry_run: bool = False,
    ) -> ToolEnvelope:
        """Account for a finished call and return `envelope` unchanged. Never raises.

        Metrics and the log line are synchronous and come first, so a caller that hangs up still
        leaves them. All the audit writing of one call shares ONE bounded wait.
        """
        now = self._clock.monotonic()
        duration_s = max(0.0, now - started)
        self._report(ctx, envelope, duration_s, dry_run=dry_run)
        record = self._record_of(
            ctx, envelope, duration_s, tainted=tainted, text=text, dry_run=dry_run
        )
        outgoing = self._to_write(ctx, record, now)
        await record_all_within(self._audit, outgoing, self._refusals, self._clock, self._telemetry)
        return envelope

    async def flush(self) -> None:
        """Write every refusal still tallied, whatever its window; for shutdown. Never raises."""
        outgoing = self._refusals.due(self._clock.monotonic(), even_open=True)
        await record_all_within(self._audit, outgoing, self._refusals, self._clock, self._telemetry)

    def _report(
        self, ctx: CallContext, envelope: ToolEnvelope, duration_s: float, *, dry_run: bool
    ) -> None:
        """Count and log the call. Client, tool and request are bound context, not fields.

        The log line has the true status and reason. The page counts a question like an answer.
        """
        kind, status = ctx.client.kind, envelope.status
        if status is EnvelopeStatus.NEEDS_CONFIRMATION:
            status = EnvelopeStatus.OK
        self._telemetry.count(MetricName.TOOL_CALLS, tool=ctx.tool, status=status, client_kind=kind)
        self._telemetry.observe(MetricName.TOOL_CALL_DURATION, duration_s, tool=ctx.tool)
        if status is EnvelopeStatus.REFUSED:
            reason = None if envelope.reason in _OF_A_CONFIRMATION else envelope.reason
            self._telemetry.count(MetricName.TOOL_REFUSALS, tool=ctx.tool, reason=reason)
        self._telemetry.event(
            LogEvent.TOOL_CALL_FINISHED,
            status=envelope.status,
            reason=envelope.reason,
            duration_ms=round(duration_s * _MS_PER_S, 3),
            contract=envelope.contract,
            dry_run=dry_run,
            replayed=_replayed(envelope),
        )

    def _to_write(
        self, ctx: CallContext, record: AuditRecord, now: float
    ) -> list[Outgoing[_TallyKey]]:
        """What this call adds to the trail. Its own record goes first, to pass a slow sink."""
        spec = ENTRY_POINTS[ctx.tool]
        reason = record.reason
        own: list[Outgoing[_TallyKey]] = []
        if spec.audited or record.status is not EnvelopeStatus.OK:
            if reason is None or reason not in COALESCED_REASONS:
                own = [Outgoing(record)]
            else:
                counted = self._refusals.offer(
                    (ctx.client.client_id, spec.bucket, reason), record, now
                )
                own = [] if counted is None else [counted]
        return [*own, *self._refusals.due(now)]

    def _record_of(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        duration_s: float,
        *,
        tainted: bool | None,
        text: str | None,
        dry_run: bool,
    ) -> AuditRecord:
        """Build the TOOL_CALL record. `tainted` is the server's view, exactly as it was given."""
        stored_text = digest = None
        if text is not None:
            stored_text, digest = audit_text(text, envelope.status, ctx.tool)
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
            duration_ms=round(duration_s * _MS_PER_S),
            tainted=tainted,
            wake_word=ctx.claims.wake_word,
            text=stored_text,
            text_digest=digest,
            dry_run=True if dry_run else None,
            replayed=True if _replayed(envelope) else None,
        )


def _replayed(envelope: ToolEnvelope) -> bool:
    """Whether the answer is one already given: read off the answer, so the two cannot disagree."""
    return (envelope.detail or {}).get("replayed") is True

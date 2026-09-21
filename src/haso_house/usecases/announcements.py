"""A node's housekeeping and the announcements it is sent: `node_hello`, the outbox, the hook.

An automation templates the words, so every announcement is untrusted text: it goes to the queue
and to nothing else, neither a log line nor an audit record. A node reaches only its own outbox.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import (
    CONTRACT_MIN,
    CONTRACT_VERSION,
    AnnouncementDraft,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallContext,
    ClientId,
    ClientKind,
    EntryPoint,
    HelloReply,
    NodeManifest,
    OutboxAck,
    OutboxItem,
    ReasonCode,
    TaintCause,
    ToolEnvelope,
)
from haso_house.ports import (
    AnnouncementQueue,
    AuditSink,
    CallGuard,
    ClientDirectory,
    Clock,
    LogEvent,
    MetricName,
    OutboxAccessError,
    OutboxCue,
    OutboxFullError,
    OutboxStoreError,
    PolicyDecider,
    ResourceRefusedError,
    StoreOperation,
    TaintLedger,
    Telemetry,
    record_within,
    wait_at_most,
)

QUEUE_WAIT_S = 10.0
"""Longest wait for the queue, which bounds its own disk writes but not the wait for a turn."""

CUE_WAIT_S = 2.0
"""Longest wait for a cue to leave. A lost cue costs latency only: nodes poll every 30 seconds."""


class AnnouncementService:
    """Implements `AnnounceUseCase` and `NodeUseCase`: the hook, the handshake and the outbox."""

    def __init__(
        self,
        guard: CallGuard,
        clients: ClientDirectory,
        policy: PolicyDecider,
        queue: AnnouncementQueue,
        cue: OutboxCue,
        taint: TaintLedger,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._guard = guard
        self._clients = clients
        self._policy = policy
        self._queue = queue
        self._cue = cue
        self._taint = taint
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range and answer with the outbox URI and the policy serial."""
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.NODE_HELLO)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = self._greeted(ctx.client.client_id, manifest)
        return await self._guard.conclude(ctx, envelope, started)

    def _greeted(self, client_id: ClientId, manifest: NodeManifest) -> ToolEnvelope:
        compatible = manifest.is_compatible
        # The manifest's two words are the only client-supplied strings that reach a log line;
        # `NodeManifest` has already restricted them to a token alphabet.
        self._telemetry.event(
            LogEvent.NODE_HELLO,
            node_name=manifest.name,
            node_version=manifest.version,
            contract_min=manifest.contract_min,
            contract_max=manifest.contract_max,
            compatible=compatible,
        )
        self._telemetry.count(MetricName.NODE_HELLOS, client_id=client_id, compatible=compatible)
        if not compatible:
            return ToolEnvelope.because(ReasonCode.CONTRACT_UNSUPPORTED)
        # The outbox is the CALLER's, named by its key and by nothing the node sent.
        reply = HelloReply(
            contract_min=CONTRACT_MIN,
            contract_max=CONTRACT_VERSION,
            outbox_uri=self._queue.uri_for(client_id),
            policy_serial=self._policy.serial,
        )
        return ToolEnvelope.ok(detail=reply.to_wire())

    async def announce(self, ctx: CallContext, draft: AnnouncementDraft) -> ToolEnvelope:
        """Queue an announcement for a voice client, cue that client, and record who asked.

        `house_unavailable` does not promise that nothing was queued: a retry may be heard twice.
        """
        ctx = replace(ctx, tool=EntryPoint.HOOK_ANNOUNCE)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = await self._queued(ctx, draft)
        return await self._guard.conclude(ctx, envelope, started)

    async def read_outbox(self, ctx: CallContext, uri: str) -> tuple[OutboxItem, ...]:
        """Return the caller's pending announcements, tainting its sessions if any is tainted.

        Raises:
            ResourceRefusedError: Admission refused the read, the URI is unknown or not the
                caller's own (`out_of_scope`), or the queue hung (`house_unavailable`).
        """
        ctx = replace(ctx, tool=EntryPoint.RESOURCE_OUTBOX)
        started = self._clock.monotonic()
        reader = ctx.client.client_id
        refusal = self._guard.admit(ctx)
        items: tuple[OutboxItem, ...] = ()
        if refusal is None:
            try:
                read = self._queue.read(uri, reader)
                items = await wait_at_most(self._clock, read, QUEUE_WAIT_S)
            except OutboxAccessError:
                refusal = ToolEnvelope.because(ReasonCode.OUT_OF_SCOPE)
            except TimeoutError:
                refusal = ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
        if refusal is not None:
            await self._guard.conclude(ctx, refusal, started)
            # It always carries its reason; should one ever not, the read stays refused.
            raise ResourceRefusedError(refusal.reason or ReasonCode.SCOPE_MISSING)
        if any(item.tainted for item in items):
            # TAINT ON DELIVERY, before the words can reach a model and before any other await.
            # The server cannot know which session will hear them, so all of the reader's are.
            self._taint.taint_sessions_of(reader, TaintCause.OUTBOX_DELIVERY)
        await self._guard.conclude(ctx, ToolEnvelope.ok(), started)
        return items

    async def acknowledge(self, ctx: CallContext, ack: OutboxAck) -> ToolEnvelope:
        """Record what the node did with an announcement and remove it from the queue."""
        ctx = replace(ctx, tool=EntryPoint.OUTBOX_ACK)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = await self._acknowledged(ctx, ack)
        return await self._guard.conclude(ctx, envelope, started)

    async def _queued(self, ctx: CallContext, draft: AnnouncementDraft) -> ToolEnvelope:
        target = self._clients.get(draft.target)
        if target is None or target.kind is not ClientKind.VOICE:
            return ToolEnvelope.because(ReasonCode.UNKNOWN_CLIENT)
        try:
            enqueue = self._queue.enqueue(draft, ctx.client.client_id)
            item = await wait_at_most(self._clock, enqueue, QUEUE_WAIT_S)
        except OutboxFullError:
            return ToolEnvelope.because(ReasonCode.OUTBOX_FULL)
        except OutboxStoreError:
            # Nothing was queued, so nobody is cued and nothing is recorded as queued.
            return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
        except TimeoutError:
            return self._gave_up_on(StoreOperation.PUT)
        await self._nudge(self._queue.uri_for(item.client_id))
        await self._record(ctx, AuditEvent.QUEUED, item)
        return ToolEnvelope.ok(detail={"id": item.item_id})

    async def _acknowledged(self, ctx: CallContext, ack: OutboxAck) -> ToolEnvelope:
        # `ack.answer` is something a person said. It is dropped HERE, before the queue, the
        # audit trail or anything else could keep it.
        bare = OutboxAck(ack.item_id, ack.result)
        try:
            acknowledge = self._queue.acknowledge(ctx.client.client_id, bare)
            item = await wait_at_most(self._clock, acknowledge, QUEUE_WAIT_S)
        except OutboxStoreError:
            return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
        except TimeoutError:
            return self._gave_up_on(StoreOperation.DISCARD)
        if item is None:
            # Unknown, or somebody else's: the queue makes no difference, and neither does this.
            return ToolEnvelope.because(ReasonCode.OUTBOX_ITEM_UNKNOWN)
        await self._record(ctx, AuditEvent.ACKED, item)
        return ToolEnvelope.ok()

    def _gave_up_on(self, operation: StoreOperation) -> ToolEnvelope:
        """Answer for a queue that HUNG, and say so where an operator looks for a stuck store.

        The change may have taken hold all the same; no item is known here, so none is recorded.
        """
        self._telemetry.event(
            LogEvent.OUTBOX_STORE_FAILED, operation=operation, error_type=TimeoutError.__name__
        )
        return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)

    async def _nudge(self, outbox_uri: str) -> None:
        try:
            await wait_at_most(self._clock, self._cue.cue(outbox_uri), CUE_WAIT_S)
        except TimeoutError:
            return  # Best effort: the node reads its outbox again within 30 seconds anyway.

    async def _record(self, ctx: CallContext, event: AuditEvent, item: OutboxItem) -> None:
        """Write the ANNOUNCEMENT record: who, which node, which item. Never the words."""
        record = AuditRecord(
            at=self._clock.now(),
            kind=AuditKind.ANNOUNCEMENT,
            event=event,
            request_id=ctx.request_id,
            client_id=ctx.client.client_id,
            client_kind=ctx.client.kind,
            target_client_id=item.client_id,
            session_id=ctx.claims.session_id,
            tool=ctx.tool,
            item_id=item.item_id,
        )
        await record_within(self._audit, record, self._clock, self._telemetry)  # the answer stands

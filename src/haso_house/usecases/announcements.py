"""Announcements: the automation hook that queues them, and the node that reads and acknowledges.

An automation templates the words, so every announcement is untrusted text. Three rules follow.
The text is handed to the queue and to nothing else: it reaches no log line and no audit record.
Delivering a tainted item taints the reader's sessions BEFORE the items leave this module, on
every read, so that whatever the words talk a language model into is refused as actuation. And
what a person answered (`OutboxAck.answer`) is dropped on arrival, so it is written nowhere.
A node reaches only its own outbox: an unknown URI and somebody else's are one and the same
refusal, as are an unknown item and somebody else's. Every wait on the queue is bounded, and a
wait that was cut short is never taken to mean that nothing happened.
"""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import replace
from typing import Protocol

from haso_house.clock import wait_at_most
from haso_house.domain.audit import AuditEvent, AuditKind, AuditRecord
from haso_house.domain.clients import ClientKind
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.node import NodeManifest
from haso_house.domain.outbox import AnnouncementDraft, OutboxAck, OutboxItem
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TaintCause
from haso_house.ports.admission import CallGuard
from haso_house.ports.announcements import AnnouncementQueue, OutboxAccessError, OutboxFullError
from haso_house.ports.application import ResourceRefusedError
from haso_house.ports.client_state import ClientDirectory, TaintLedger
from haso_house.ports.clock import Clock
from haso_house.ports.stores import AuditSink, AuditWriteError, OutboxCue, OutboxStoreError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import StoreOperation
from haso_house.ports.telemetry_metrics import MetricName

QUEUE_WAIT_S = 10.0
"""Longest wait for the queue, which bounds its own disk writes but not the wait for a turn."""

CUE_WAIT_S = 2.0
"""Longest wait for a cue to leave. A lost cue costs latency only: nodes poll every 30 seconds."""

AUDIT_WAIT_S = 5.0
"""Longest wait for one audit write. These records are written after the fact; the answer stands."""


class AnnouncementService:
    """Implements `AnnounceUseCase`, and the outbox half of `NodeUseCase`."""

    def __init__(  # noqa: PLR0917  (eight collaborators, passed in as the composition root has them)
        self,
        guard: CallGuard,
        clients: ClientDirectory,
        queue: AnnouncementQueue,
        cue: OutboxCue,
        taint: TaintLedger,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        """Compose the service.

        Args:
            guard: Admits and concludes every call, the outbox read included.
            clients: Says whether an announcement's target is a voice client.
            queue: The per-client queue; it also owns the outbox URIs and checks them.
            cue: Tells a connected node that its outbox changed.
            taint: Told whenever untrusted text is handed to a node.
            audit: Where `announcement` records (queued, acked) go. Never the text.
            clock: Times calls and records, and bounds every wait.
            telemetry: Reports a queue or an audit write that HUNG. One that failed has
                reported itself.
        """
        self._guard = guard
        self._clients = clients
        self._queue = queue
        self._cue = cue
        self._taint = taint
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry

    async def announce(self, ctx: CallContext, draft: AnnouncementDraft) -> ToolEnvelope:
        """Queue an announcement for a voice client, cue that client, and record who asked.

        `house_unavailable` after a queue that HUNG does not promise that nothing was queued: a
        caller that tries again may be heard twice.
        """
        # Admitted and accounted for as the entry point this IS, whatever an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.HOOK_ANNOUNCE)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = await self._queued(ctx, draft)
        return await self._guard.conclude(ctx, envelope, started)

    async def read_outbox(self, ctx: CallContext, uri: str) -> tuple[OutboxItem, ...]:
        """Return the caller's pending announcements, tainting its sessions if any is tainted.

        Raises:
            ResourceRefusedError: Admission refused the read; the URI is unknown or is not the
                caller's own (`out_of_scope`; the two cannot be told apart); or the queue did
                not answer in time (`house_unavailable`). A read that failed is not an empty
                outbox, and the node reads again at its next beat.
        """
        ctx = replace(ctx, tool=EntryPoint.RESOURCE_OUTBOX)
        started = self._clock.monotonic()
        reader = ctx.client.client_id
        refusal = self._guard.admit(ctx)
        items: tuple[OutboxItem, ...] = ()
        if refusal is None:
            try:
                items = await self._bounded(self._queue.read(uri, reader), QUEUE_WAIT_S)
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
            item = await self._bounded(enqueue, QUEUE_WAIT_S)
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
            item = await self._bounded(acknowledge, QUEUE_WAIT_S)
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

        The port promises "nothing was queued" (or removed) for its own errors only. A wait that
        was cut short may have been cut AFTER the change took hold, so the item can still be
        delivered (or be gone) with no `announcement` record to its name. No item is known here,
        so none is cued or recorded; this log line and the call's own record are the trace.
        """
        self._telemetry.event(
            LogEvent.OUTBOX_STORE_FAILED, operation=operation, error_type=TimeoutError.__name__
        )
        return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)

    async def _nudge(self, outbox_uri: str) -> None:
        try:
            await self._bounded(self._cue.cue(outbox_uri), CUE_WAIT_S)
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
        try:
            await self._bounded(self._audit.record(record), AUDIT_WAIT_S)
        except AuditWriteError:
            return  # The sink has logged and counted its own failure; the answer stands.
        except TimeoutError:
            # A sink that hangs has reported nothing, so this is the only trace of the lost record.
            self._telemetry.event(
                LogEvent.AUDIT_WRITE_FAILED,
                kind=AuditKind.ANNOUNCEMENT,
                error_type=TimeoutError.__name__,
            )
            self._telemetry.count(MetricName.AUDIT_WRITE_FAILURES)

    async def _bounded[ResultT](self, work: Awaitable[ResultT], seconds: float) -> ResultT:
        return await wait_at_most(self._clock, work, seconds)


class Greeter(Protocol):
    """Whatever answers `node_hello` (`usecases.hello.HelloService`), as the facade sees it."""

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range and answer with the outbox URI and the policy serial."""
        ...


class NodeService:
    """Implements `NodeUseCase` by delegation: the handshake there, the outbox here."""

    def __init__(self, hello: Greeter, announcements: AnnouncementService) -> None:
        """Compose the facade.

        Args:
            hello: Answers `node_hello`. A port of its own, so that use cases import no use case.
            announcements: Serves the node's outbox read and its acknowledgements.
        """
        self._hello = hello
        self._announcements = announcements

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range and answer with the outbox URI and the policy serial."""
        return await self._hello.hello(ctx, manifest)

    async def read_outbox(self, ctx: CallContext, uri: str) -> tuple[OutboxItem, ...]:
        """Return the caller's pending announcements, tainting its sessions if any is tainted.

        Raises:
            ResourceRefusedError: Admission refused the read, the URI is not the caller's own, or
                the queue did not answer in time.
        """
        return await self._announcements.read_outbox(ctx, uri)

    async def acknowledge(self, ctx: CallContext, ack: OutboxAck) -> ToolEnvelope:
        """Record what the node did with an announcement and remove it from the queue."""
        return await self._announcements.acknowledge(ctx, ack)

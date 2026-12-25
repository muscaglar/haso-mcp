"""A node's housekeeping and the announcements it is sent: `node_hello`, the outbox, the pull.

An announcement is what Home Assistant wrote into a text helper a node lists under
`announce_from`. The words go to the queue and to nothing else, neither a log line nor an audit
record, and nothing is ever written back. A node reaches only its own outbox.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace

from haso_house.domain import (
    ANNOUNCE_DOMAIN,
    CONTRACT_MIN,
    CONTRACT_VERSION,
    MAX_ANNOUNCEMENT_LENGTH,
    AnnouncementDraft,
    AnnounceSource,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallContext,
    Client,
    ClientId,
    EntityId,
    EntryPoint,
    HelloReply,
    NodeManifest,
    OutboxAck,
    OutboxItem,
    RateBucket,
    ReasonCode,
    StateChanged,
    TaintCause,
    ToolEnvelope,
    entity_domain,
)
from haso_house.ports import (
    AnnouncementQueue,
    AnnounceOutcome,
    AuditSink,
    CallGuard,
    ClientDirectory,
    Clock,
    HouseNotSyncedError,
    HouseView,
    LogEvent,
    MetricName,
    OutboxAccessError,
    OutboxCue,
    OutboxFullError,
    OutboxStoreError,
    PolicyDecider,
    RateLimiter,
    ResourceRefusedError,
    StateFeed,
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

HELPER_BACKLOG_LIMIT = 64
"""Most helper changes that wait while the queue is busy; more are dropped and counted."""


class AnnouncementService:
    """Implements `NodeUseCase`: the handshake, the outbox read and its acknowledgement."""

    def __init__(
        self,
        guard: CallGuard,
        policy: PolicyDecider,
        queue: AnnouncementQueue,
        taint: TaintLedger,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._guard = guard
        self._policy = policy
        self._queue = queue
        self._taint = taint
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range; answer the outbox URI, the policy serial and whose key it is."""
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
        self._telemetry.count(MetricName.NODE_HELLOS, compatible=compatible)
        if not compatible:
            return ToolEnvelope.because(ReasonCode.CONTRACT_UNSUPPORTED)
        # The outbox is the CALLER's, named by its key and by nothing the node sent.
        reply = HelloReply(
            contract_min=CONTRACT_MIN,
            contract_max=CONTRACT_VERSION,
            outbox_uri=self._queue.uri_for(client_id),
            policy_serial=self._policy.serial,
            client_id=client_id,
        )
        return ToolEnvelope.ok(detail=reply.to_wire())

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
            _report_hung_queue(self._telemetry, StoreOperation.DISCARD)
            return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
        if item is None:
            # Unknown, or somebody else's: the queue makes no difference, and neither does this.
            return ToolEnvelope.because(ReasonCode.OUTBOX_ITEM_UNKNOWN)
        record = AuditRecord(
            at=self._clock.now(),
            kind=AuditKind.ANNOUNCEMENT,
            event=AuditEvent.ACKED,
            request_id=ctx.request_id,
            client_id=ctx.client.client_id,
            client_kind=ctx.client.kind,
            target_client_id=item.client_id,
            session_id=ctx.claims.session_id,
            tool=ctx.tool,
            item_id=item.item_id,
        )
        await record_within(self._audit, record, self._clock, self._telemetry)  # the answer stands
        return ToolEnvelope.ok()


def _report_hung_queue(telemetry: Telemetry, operation: StoreOperation) -> None:
    """Say that the queue HUNG, where an operator looks for a stuck store.

    The change may have taken hold all the same; no item is known, so none is recorded.
    """
    telemetry.event(
        LogEvent.OUTBOX_STORE_FAILED, operation=operation, error_type=TimeoutError.__name__
    )


class AnnouncementPull:
    """The background service that queues what a listed text helper says, for every lister.

    Read-only by construction: `ANNOUNCE_DOMAIN` is in no service table. Only a CHANGE counts,
    so the value a helper holds when the house is loaded or reloaded is never spoken.
    """

    def __init__(
        self,
        feed: StateFeed,
        house: HouseView,
        clients: ClientDirectory,
        limiter: RateLimiter,
        queue: AnnouncementQueue,
        cue: OutboxCue,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._feed = feed
        self._house = house
        self._clients = clients
        self._limiter = limiter
        self._queue = queue
        self._cue = cue
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry

    async def run(self) -> None:
        """Watch the feed until cancelled; cancelling unsubscribes."""
        backlog: asyncio.Queue[StateChanged] = asyncio.Queue(maxsize=HELPER_BACKLOG_LIMIT)

        def enqueue(event: StateChanged) -> None:
            # Runs inside the connection's receive path: quick, and it never raises. Any other
            # entity of the house costs this one comparison.
            if entity_domain(event.entity_id) != ANNOUNCE_DOMAIN:
                return
            try:
                backlog.put_nowait(event)
            except asyncio.QueueFull:
                self._drop(AnnounceOutcome.BACKLOG_FULL)

        unsubscribe = self._feed.watch(enqueue)
        try:
            while True:
                await self._handle(await backlog.get())
        finally:
            unsubscribe()

    async def _handle(self, event: StateChanged) -> None:
        listeners = self._listeners_of(event.entity_id)
        if not listeners:
            return
        text, dropped = _sentence_of(event)
        if dropped is not None:
            self._drop(dropped)
            return
        queued = 0
        for client, source in listeners:
            with self._telemetry.bound(client_id=client.client_id):
                queued += await self._queue_for(client, source, text, event.entity_id)
        self._telemetry.event(LogEvent.ANNOUNCE_PULLED, clients=queued, length=len(text))

    def _listeners_of(self, helper: EntityId) -> list[tuple[Client, AnnounceSource]]:
        """Who lists `helper`, and how each rates it; nobody while the house cannot tell."""
        listed = [
            (client, source)
            for client in self._clients.everyone()
            for source in client.announce_from
            if not client.suspended  # it cannot read its outbox, so nothing is kept for it
        ]
        if not listed:
            return []
        try:
            snapshot = self._house.snapshot()
        except HouseNotSyncedError:
            self._drop(AnnounceOutcome.HOUSE_NOT_SYNCED)  # an upper bound: any text helper
            return []
        entity = snapshot.entity(helper)
        if entity is None or snapshot.by_ref(entity.ref) != entity:
            return []  # unknown, or a reference that two entities carry: fail closed
        return [(client, source) for client, source in listed if source.entity == entity.ref]

    async def _queue_for(
        self, client: Client, source: AnnounceSource, text: str, helper: EntityId
    ) -> bool:
        """Queue `text` for one lister, cue it and put it on record; False when it was dropped."""
        if self._limiter.try_acquire(client, RateBucket.ANNOUNCE) > 0.0:
            self._drop(AnnounceOutcome.RATE_LIMITED)  # the limiter has said which bucket
            return False
        draft = AnnouncementDraft(
            client.client_id, text, priority=source.priority, tainted=source.tainted
        )
        try:
            item = await wait_at_most(self._clock, self._queue.enqueue(draft), QUEUE_WAIT_S)
        except OutboxFullError:
            self._drop(AnnounceOutcome.OUTBOX_FULL)
            return False
        except (OutboxStoreError, TimeoutError) as error:
            if isinstance(error, TimeoutError):  # a store that FAILED has reported itself
                _report_hung_queue(self._telemetry, StoreOperation.PUT)
            self._drop(AnnounceOutcome.STORE_FAILED)
            return False
        with contextlib.suppress(TimeoutError):  # best effort: the node polls every 30 seconds
            cue = self._cue.cue(self._queue.uri_for(client.client_id))
            await wait_at_most(self._clock, cue, CUE_WAIT_S)
        record = AuditRecord(
            at=self._clock.now(),
            kind=AuditKind.ANNOUNCEMENT,
            event=AuditEvent.QUEUED,
            target_client_id=item.client_id,
            entity_ids=(helper,),
            item_id=item.item_id,
            priority=item.priority,
            tainted=item.tainted,
        )
        await record_within(self._audit, record, self._clock, self._telemetry)  # it stays queued
        self._telemetry.count(MetricName.ANNOUNCEMENTS_PULLED, outcome=AnnounceOutcome.QUEUED)
        return True

    def _drop(self, reason: AnnounceOutcome) -> None:
        self._telemetry.event(LogEvent.ANNOUNCE_DROPPED, reason=reason)
        self._telemetry.count(MetricName.ANNOUNCEMENTS_PULLED, outcome=reason)


_RESTORING = "unavailable"
"""The state a helper has while Home Assistant reloads it; what follows is its restored value."""


def _sentence_of(event: StateChanged) -> tuple[str, AnnounceOutcome | None]:
    """The one line to speak for a helper's change, or why there is none.

    Only an EDGE speaks: a new, non-empty text that differs from the text before it. A helper
    that has only just appeared (no state before), or that comes back from `unavailable` (Home
    Assistant reloaded its helpers and RESTORED the old sentence), sets the baseline instead. A
    helper that never had a value (`unknown`) is as good as a cleared one: its first text speaks.
    """
    new, old = event.new_state, event.old_state
    text = _one_line(new.state) if new is not None and new.is_available else ""
    if not text:
        return "", AnnounceOutcome.EMPTY
    if old is None or old.state == _RESTORING:
        return "", AnnounceOutcome.BASELINE
    if _one_line(old.state) == text:
        return "", AnnounceOutcome.DUPLICATE
    return text, None


def _one_line(state: str) -> str:
    """`state` as one speakable line: no control characters, single spaces, at most the cap."""
    kept = (char if char.isprintable() else " " if char.isspace() else "" for char in state)
    return " ".join("".join(kept).split())[:MAX_ANNOUNCEMENT_LENGTH].strip()

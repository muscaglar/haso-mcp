"""A node's outbox: it reads and acknowledges only its OWN items.

Untrusted words taint before they are handed over, and what a person answered is written
nowhere. Each test of a refusal or of the taint guards a security rule and goes red without it.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from haso_house.domain import (
    AckResult,
    AnnouncementDraft,
    AuditEvent,
    CallContext,
    ClientId,
    EntryPoint,
    EnvelopeStatus,
    NodeManifest,
    OutboxAck,
    OutboxItem,
    OutboxItemId,
    ReasonCode,
    TaintCause,
    ToolEnvelope,
    TurnClaims,
)
from haso_house.ports import LogEvent, LogLevel, ResourceRefusedError, StoreOperation
from haso_house.testing import (
    FakeClock,
    InMemoryAnnouncementQueue,
    RecordingCallGuard,
    RecordingTaintLedger,
    SequentialIdSource,
    clean_claims,
)
from tests.usecases_reads_node.rig import (
    HOOKS,
    KITCHEN,
    LOUNGE,
    HeldQueue,
    NodeRig,
    as_kitchen,
    build_node_rig,
    everything_emitted,
    finish,
)

READ = as_kitchen(EntryPoint.RESOURCE_OUTBOX)


class OwnWordsQueue(InMemoryAnnouncementQueue):
    """A queue whose items were written by the SERVER's own code, so they are not tainted."""

    async def read(self, uri: str, reader: ClientId) -> tuple[OutboxItem, ...]:
        return tuple(replace(item, tainted=False) for item in await super().read(uri, reader))


class ConclusionOrderGuard(RecordingCallGuard):
    """Notes how many taint sweeps had happened by the time each call was concluded."""

    def __init__(self, ledger: RecordingTaintLedger) -> None:
        super().__init__()
        self._ledger = ledger
        self.sweeps_at_conclusion: list[int] = []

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
        self.sweeps_at_conclusion.append(len(self._ledger.swept))
        return await super().conclude(
            ctx, envelope, started, tainted=tainted, text=text, dry_run=dry_run
        )


async def _announce(
    rig: NodeRig, target: ClientId = KITCHEN, text: str = "Dinner is ready."
) -> None:
    await rig.queue.enqueue(AnnouncementDraft(target, text), HOOKS)


async def test_a_node_reads_its_own_outbox_and_the_read_is_concluded_with_ok() -> None:
    rig = build_node_rig()
    await _announce(rig)
    await _announce(rig, LOUNGE, "The lounge's business.")

    items = await rig.announcements.read_outbox(READ, rig.queue.uri_for(KITCHEN))

    assert [item.text for item in items] == ["Dinner is ready."]
    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [
        (EntryPoint.RESOURCE_OUTBOX, True)
    ]
    assert [done.envelope for done in rig.guard.concluded] == [ToolEnvelope.ok()]


async def test_an_unknown_uri_and_somebody_elses_uri_are_the_same_refusal() -> None:
    rig = build_node_rig()
    await _announce(rig, LOUNGE, "The lounge's business.")
    refusals: list[ResourceRefusedError] = []

    for uri in ("house://outbox/no-such-token", rig.queue.uri_for(LOUNGE), "", "kitchen-node"):
        with pytest.raises(ResourceRefusedError) as refused:
            await rig.announcements.read_outbox(READ, uri)
        refusals.append(refused.value)

    assert {error.reason for error in refusals} == {ReasonCode.OUT_OF_SCOPE}
    assert len({str(error) for error in refusals}) == 1, "the message tells the two cases apart"
    concluded = [done.envelope for done in rig.guard.concluded]
    assert concluded == [ToolEnvelope.because(ReasonCode.OUT_OF_SCOPE)] * 4
    assert rig.taint.swept == [], "nothing was delivered, so nothing is tainted"


async def test_delivering_a_tainted_item_taints_every_session_of_the_reader() -> None:
    rig = build_node_rig()
    assert rig.taint.observe(KITCHEN, clean_claims("before-dinner")) is False
    assert rig.taint.observe(LOUNGE, clean_claims("lounge-session")) is False
    await _announce(rig)

    (item,) = await rig.announcements.read_outbox(READ, rig.queue.uri_for(KITCHEN))

    assert item.tainted is True
    assert rig.taint.swept == [(KITCHEN, TaintCause.OUTBOX_DELIVERY)]
    assert rig.taint.observe(KITCHEN, clean_claims("before-dinner")) is True
    assert rig.taint.observe(LOUNGE, clean_claims("lounge-session")) is False, "only the reader"


async def test_the_sessions_are_tainted_before_the_read_is_concluded() -> None:
    ledger = RecordingTaintLedger()
    guard = ConclusionOrderGuard(ledger)
    rig = build_node_rig(guard=guard, taint=ledger)
    await _announce(rig)

    await rig.announcements.read_outbox(READ, rig.queue.uri_for(KITCHEN))

    assert guard.sweeps_at_conclusion == [1], "an await came between the delivery and the taint"


async def test_every_read_of_a_waiting_tainted_item_taints_again() -> None:
    rig = build_node_rig()
    await _announce(rig)
    uri = rig.queue.uri_for(KITCHEN)

    await rig.announcements.read_outbox(READ, uri)
    await rig.announcements.read_outbox(READ, uri)  # a session opened in between hears it too

    assert rig.taint.swept == [(KITCHEN, TaintCause.OUTBOX_DELIVERY)] * 2


async def test_an_empty_outbox_and_the_servers_own_words_taint_nothing() -> None:
    clock = FakeClock()
    own_words = OwnWordsQueue(clock, SequentialIdSource("item"))
    rig = build_node_rig(queue=own_words, clock=clock)
    uri = rig.queue.uri_for(KITCHEN)

    assert await rig.announcements.read_outbox(READ, uri) == ()
    await _announce(rig)
    (item,) = await rig.announcements.read_outbox(READ, uri)

    assert item.tainted is False
    assert rig.taint.swept == []


@pytest.mark.parametrize(
    "reason", [ReasonCode.SCOPE_MISSING, ReasonCode.CLIENT_SUSPENDED, ReasonCode.RATE_LIMITED]
)
async def test_a_refused_admission_raises_its_reason_is_concluded_and_delivers_nothing(
    reason: ReasonCode,
) -> None:
    rig = build_node_rig()
    await _announce(rig)
    rig.guard.refusal = ToolEnvelope.because(reason)

    with pytest.raises(ResourceRefusedError) as refused:
        await rig.announcements.read_outbox(READ, rig.queue.uri_for(KITCHEN))

    assert refused.value.reason is reason
    assert [done.envelope for done in rig.guard.concluded] == [rig.guard.refusal]
    assert rig.taint.swept == [], "a refused read delivered nothing"


async def test_a_refusal_without_a_reason_still_refuses() -> None:
    rig = build_node_rig()
    rig.guard.refusal = ToolEnvelope.ok()  # a guard gone wrong: it refuses, and cannot say why

    with pytest.raises(ResourceRefusedError) as refused:
        await rig.announcements.read_outbox(READ, rig.queue.uri_for(KITCHEN))

    assert refused.value.reason is ReasonCode.SCOPE_MISSING


async def test_a_queue_that_never_answers_is_a_failed_read_and_not_an_empty_outbox() -> None:
    clock = FakeClock()
    queue = HeldQueue(clock)
    rig = build_node_rig(queue=queue, clock=clock)
    await _announce(rig)
    queue.gate.shut = True

    call = asyncio.create_task(rig.announcements.read_outbox(READ, queue.uri_for(KITCHEN)))
    await finish(clock, call, 10)

    failed = call.exception()
    assert isinstance(failed, ResourceRefusedError), "an empty outbox was served for a stuck one"
    assert failed.reason is ReasonCode.HOUSE_UNAVAILABLE
    assert [done.envelope for done in rig.guard.concluded] == [
        ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
    ]
    assert (queue.gate.abandoned, clock.sleepers, rig.taint.swept) == (1, 0, [])


class NoClaimsLedger(RecordingTaintLedger):
    """A taint ledger that objects to being shown a claim: a node's housekeeping carries none."""

    def observe(self, client_id: ClientId, claims: TurnClaims) -> bool:
        raise AssertionError("a call made outside any turn was folded into the taint ledger")


async def test_housekeeping_outside_a_turn_consults_no_taint_ledger_and_warns_of_nothing() -> None:
    rig = build_node_rig(taint=NoClaimsLedger())
    await _announce(rig)
    outside = replace(READ, claims=TurnClaims.untrusted())

    (item,) = await rig.announcements.read_outbox(outside, rig.queue.uri_for(KITCHEN))
    await rig.announcements.hello(outside, NodeManifest("voice-node", "0.1.0", 1, 1))
    await rig.announcements.acknowledge(outside, OutboxAck(item.item_id, AckResult.SPOKEN))

    assert [done.tainted for done in rig.guard.concluded] == [None, None, None]
    levels = {event.level for event in rig.telemetry.events}
    assert levels == {LogLevel.INFO}, "only the heartbeat: no claim is no event worth a warning"


async def test_an_outbox_read_is_admitted_as_one_whatever_the_adapter_wrote() -> None:
    rig = build_node_rig()

    await rig.announcements.read_outbox(as_kitchen(EntryPoint.FIND), rig.queue.uri_for(KITCHEN))

    assert [ctx.tool for ctx, _ in rig.guard.admitted] == [EntryPoint.RESOURCE_OUTBOX], (
        "admitted under house:read, the scope of another tool, instead of node:self"
    )
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.RESOURCE_OUTBOX]


ACK = as_kitchen(EntryPoint.OUTBOX_ACK)
ANSWER = "the alarm code is four seven one one"


async def _queued_for(rig: NodeRig, target: ClientId = KITCHEN) -> OutboxItem:
    return await rig.queue.enqueue(AnnouncementDraft(target, "Dinner is ready."), HOOKS)


async def _waiting(rig: NodeRig, client_id: ClientId) -> list[OutboxItemId]:
    items = await rig.queue.read(rig.queue.uri_for(client_id), client_id)
    return [item.item_id for item in items]


async def test_an_acknowledged_item_leaves_the_queue_and_an_audit_record() -> None:
    rig = build_node_rig()
    item = await _queued_for(rig)

    envelope = await rig.announcements.acknowledge(ACK, OutboxAck(item.item_id, AckResult.SPOKEN))

    assert envelope.to_wire() == {"contract": 1, "status": "ok"}, "no detail and nothing to say"
    assert await _waiting(rig, KITCHEN) == []
    (record,) = rig.audit.records
    assert record.to_wire() == {
        "at": rig.clock.now().isoformat(),
        "kind": "announcement",
        "event": "acked",
        "request_id": "request-1",
        "client_id": "kitchen-node",
        "target_client_id": "kitchen-node",
        "client_kind": "voice",
        "session_id": "session-1",
        "tool": "outbox_ack",
        "item_id": item.item_id,
    }
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_an_unknown_item_and_somebody_elses_item_are_the_same_refusal() -> None:
    rig = build_node_rig()
    theirs = await _queued_for(rig, LOUNGE)

    foreign = await rig.announcements.acknowledge(ACK, OutboxAck(theirs.item_id, AckResult.SPOKEN))
    unknown = await rig.announcements.acknowledge(
        ACK, OutboxAck(OutboxItemId("no-such-item"), AckResult.SPOKEN)
    )

    assert (foreign.status, foreign.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.OUTBOX_ITEM_UNKNOWN,
    )
    assert json.dumps(foreign.to_wire()) == json.dumps(unknown.to_wire())
    assert await _waiting(rig, LOUNGE) == [theirs.item_id], "a node removed another node's item"
    assert rig.audit.records == []


async def test_what_a_person_answered_is_written_nowhere() -> None:
    rig = build_node_rig()
    item = await _queued_for(rig)

    envelope = await rig.announcements.acknowledge(
        ACK, OutboxAck(item.item_id, AckResult.SPOKEN, answer=ANSWER)
    )

    assert envelope.status is EnvelopeStatus.OK
    assert [ack.answer for ack in rig.queue.acks] == [None], "the answer travelled on to the queue"
    assert [ack.result for ack in rig.queue.acks] == [AckResult.SPOKEN]
    assert ANSWER not in json.dumps([record.to_wire() for record in rig.audit.records])
    assert ANSWER not in json.dumps(envelope.to_wire())
    assert ANSWER not in everything_emitted(rig.telemetry)
    assert all(done.text is None for done in rig.guard.concluded)


async def test_a_store_failure_is_unavailable_and_the_item_keeps_waiting() -> None:
    rig = build_node_rig()
    item = await _queued_for(rig)
    rig.queue.failing = True

    envelope = await rig.announcements.acknowledge(ACK, OutboxAck(item.item_id, AckResult.FAILED))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_UNAVAILABLE,
    )
    assert rig.audit.records == [], "recorded as acknowledged while it still waits"
    assert await _waiting(rig, KITCHEN) == [item.item_id]


async def test_a_queue_that_never_answers_is_given_up_on() -> None:
    clock = FakeClock()
    queue = HeldQueue(clock)
    rig = build_node_rig(queue=queue, clock=clock)
    item = await _queued_for(rig)
    queue.gate.shut = True

    ack = OutboxAck(item.item_id, AckResult.SKIPPED)
    call = asyncio.create_task(rig.announcements.acknowledge(ACK, ack))
    await finish(clock, call, 10)

    assert call.result().reason is ReasonCode.HOUSE_UNAVAILABLE
    assert (queue.gate.abandoned, clock.sleepers, rig.audit.records) == (1, 0, [])
    (stuck,) = rig.telemetry.events_named(LogEvent.OUTBOX_STORE_FAILED)
    assert stuck.level is LogLevel.ERROR, "the item may be gone with no `acked` record"
    assert dict(stuck.fields) == {
        "operation": StoreOperation.DISCARD,
        "error_type": "TimeoutError",
    }


async def test_a_refused_admission_is_concluded_and_acknowledges_nothing() -> None:
    rig = build_node_rig()
    item = await _queued_for(rig)
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.CLIENT_SUSPENDED)

    envelope = await rig.announcements.acknowledge(ACK, OutboxAck(item.item_id, AckResult.SPOKEN))

    assert envelope == rig.guard.refusal
    assert [done.envelope for done in rig.guard.concluded] == [envelope]
    assert await _waiting(rig, KITCHEN) == [item.item_id]
    assert rig.audit.records == []


async def test_an_acknowledgement_is_admitted_as_one_whatever_the_adapter_wrote() -> None:
    rig = build_node_rig()
    item = await _queued_for(rig)

    await rig.announcements.acknowledge(
        as_kitchen(EntryPoint.QUERY), OutboxAck(item.item_id, AckResult.SPOKEN)
    )

    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [
        (EntryPoint.OUTBOX_ACK, True)
    ]
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.OUTBOX_ACK]
    assert [record.event for record in rig.audit.records] == [AuditEvent.ACKED]

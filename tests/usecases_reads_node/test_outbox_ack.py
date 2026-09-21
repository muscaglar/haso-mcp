"""`outbox_ack`: a node acknowledges its OWN items; what a person answered is written nowhere."""

from __future__ import annotations

import asyncio
import json

from haso_house.domain.audit import AuditEvent
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import AckResult, AnnouncementDraft, OutboxAck, OutboxItem
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import StoreOperation
from haso_house.testing.fake_clock import FakeClock
from haso_house.usecases.announcements import QUEUE_WAIT_S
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
    await finish(clock, call, QUEUE_WAIT_S)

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

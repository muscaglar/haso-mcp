"""The announce hook: who may be announced to, and what a success or a failure leaves behind."""

from __future__ import annotations

import asyncio
import json

import pytest

from haso_house.domain.audit import AuditEvent, AuditKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import ClientId
from haso_house.domain.outbox import (
    MAX_OUTBOX_DEPTH,
    AnnouncementDraft,
    OutboxItem,
    OutboxPriority,
)
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TurnClaims
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import StoreOperation
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import automation_client, call_context
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.memory_queue import InMemoryAnnouncementQueue
from haso_house.usecases.announcements import AUDIT_WAIT_S, CUE_WAIT_S, QUEUE_WAIT_S
from tests.usecases_reads_node.rig import (
    HOOKS,
    KITCHEN,
    HeldAuditSink,
    HeldCue,
    HeldQueue,
    NodeRig,
    build_node_rig,
    finish,
)

WASHING = "The washing machine has finished."
HOOK = call_context(
    automation_client(HOOKS), EntryPoint.HOOK_ANNOUNCE, claims=TurnClaims.untrusted()
)


class QueuesThenHangs(InMemoryAnnouncementQueue):
    """A queue that makes the item durable and visible and only THEN hangs: a slow tidy-up."""

    async def enqueue(self, draft: AnnouncementDraft, posted_by: ClientId) -> OutboxItem:
        item = await super().enqueue(draft, posted_by)
        await asyncio.Event().wait()
        return item


def _draft(target: ClientId = KITCHEN, text: str = WASHING) -> AnnouncementDraft:
    return AnnouncementDraft(target, text, OutboxPriority.NORMAL, ttl_s=300.0)


async def _waiting(rig: NodeRig, client_id: ClientId = KITCHEN) -> list[str]:
    items = await rig.queue.read(rig.queue.uri_for(client_id), client_id)
    return [item.text for item in items]


async def test_a_success_queues_cues_the_targets_outbox_audits_and_answers_the_id() -> None:
    rig = build_node_rig()

    envelope = await rig.announcements.announce(HOOK, _draft())

    assert envelope.to_wire() == {"contract": 1, "status": "ok", "detail": {"id": "item-1"}}
    assert await _waiting(rig) == [WASHING]
    assert rig.cue.cues == [rig.queue.uri_for(KITCHEN)], "the TARGET's outbox, not the caller's"
    (record,) = rig.audit.records
    assert record.to_wire() == {
        "at": rig.clock.now().isoformat(),
        "kind": "announcement",
        "event": "queued",
        "request_id": "request-1",
        "client_id": "house-automations",
        "target_client_id": "kitchen-node",
        "client_kind": "automation",
        "tool": "hook_announce",
        "item_id": "item-1",
    }
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_the_words_of_an_announcement_reach_the_queue_and_nothing_else() -> None:
    rig = build_node_rig()

    envelope = await rig.announcements.announce(HOOK, _draft())

    assert WASHING not in json.dumps([record.to_wire() for record in rig.audit.records])
    assert WASHING not in json.dumps(envelope.to_wire())
    assert all(done.text is None for done in rig.guard.concluded)
    assert rig.telemetry.events == []
    assert rig.telemetry.metrics == []


@pytest.mark.parametrize("target", ["nobody-node", "laptop", "house-automations"])
async def test_a_target_that_is_unknown_or_is_no_voice_client_is_refused_alike(target: str) -> None:
    rig = build_node_rig()

    envelope = await rig.announcements.announce(HOOK, _draft(ClientId(target)))
    unknown = await rig.announcements.announce(HOOK, _draft(ClientId("somebody-else")))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.UNKNOWN_CLIENT,
    )
    assert envelope == unknown
    assert await _waiting(rig, ClientId(target)) == [], "queued for something that cannot speak"
    assert (rig.cue.cues, rig.audit.records) == ([], [])


async def test_a_full_outbox_is_refused_and_leaves_no_cue_and_no_record() -> None:
    rig = build_node_rig()
    for _ in range(MAX_OUTBOX_DEPTH):
        await rig.announcements.announce(HOOK, _draft())

    envelope = await rig.announcements.announce(HOOK, _draft(text="One too many."))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, ReasonCode.OUTBOX_FULL)
    assert envelope.detail is None
    assert len(rig.cue.cues) == MAX_OUTBOX_DEPTH
    assert len(rig.audit.records) == MAX_OUTBOX_DEPTH
    assert "One too many." not in await _waiting(rig)


async def test_a_store_failure_is_unavailable_and_cues_and_records_nothing() -> None:
    rig = build_node_rig()
    rig.queue.failing = True

    envelope = await rig.announcements.announce(HOOK, _draft())

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_UNAVAILABLE,
    )
    assert rig.cue.cues == [], "a node was cued about an announcement that does not exist"
    assert rig.audit.records == []
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_a_queue_that_never_answers_is_given_up_on() -> None:
    clock = FakeClock()
    queue = HeldQueue(clock)
    rig = build_node_rig(queue=queue, clock=clock)
    queue.gate.shut = True

    call = asyncio.create_task(rig.announcements.announce(HOOK, _draft()))
    await rig.clock.advance(QUEUE_WAIT_S - 0.1)
    assert not call.done()
    await finish(rig.clock, call, 0.1)

    assert call.result().reason is ReasonCode.HOUSE_UNAVAILABLE
    assert queue.gate.abandoned == 1, "the abandoned write was left running"
    assert (rig.cue.cues, rig.audit.records, rig.clock.sleepers) == ([], [], 0)


async def test_a_queue_that_hangs_is_reported_because_the_item_may_be_heard_all_the_same() -> None:
    clock = FakeClock()
    rig = build_node_rig(queue=QueuesThenHangs(clock, SequentialIdSource("item")), clock=clock)

    call = asyncio.create_task(rig.announcements.announce(HOOK, _draft()))
    await finish(clock, call, QUEUE_WAIT_S)

    assert call.result().reason is ReasonCode.HOUSE_UNAVAILABLE
    assert await _waiting(rig) == [WASHING], "this double queues before it hangs"
    assert (rig.cue.cues, rig.audit.records) == ([], []), "no item is known, so none is recorded"
    (stuck,) = rig.telemetry.events  # the only trace of an item that has no audit record
    assert stuck.event is LogEvent.OUTBOX_STORE_FAILED
    assert stuck.level is LogLevel.ERROR
    assert dict(stuck.fields) == {"operation": StoreOperation.PUT, "error_type": "TimeoutError"}


async def test_a_store_that_fails_reports_itself_and_is_not_reported_twice() -> None:
    rig = build_node_rig()
    rig.queue.failing = True

    await rig.announcements.announce(HOOK, _draft())

    assert rig.telemetry.events == []


async def test_an_audit_trail_that_fails_does_not_undo_the_announcement() -> None:
    rig = build_node_rig()
    rig.audit.failing = True

    envelope = await rig.announcements.announce(HOOK, _draft())

    assert envelope.status is EnvelopeStatus.OK
    assert await _waiting(rig) == [WASHING]
    assert rig.telemetry.events == [], "the sink reports its own failure; saying it twice is noise"


async def test_an_audit_trail_that_hangs_is_given_up_on_and_that_is_reported() -> None:
    audit = HeldAuditSink()
    rig = build_node_rig(audit=audit)
    audit.gate.shut = True

    call = asyncio.create_task(rig.announcements.announce(HOOK, _draft()))
    await finish(rig.clock, call, AUDIT_WAIT_S)

    assert call.result().status is EnvelopeStatus.OK, "the record comes after the fact"
    (lost,) = rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert lost.level is LogLevel.ERROR
    assert dict(lost.fields) == {"kind": AuditKind.ANNOUNCEMENT, "error_type": "TimeoutError"}
    assert rig.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert (audit.gate.abandoned, rig.clock.sleepers) == (1, 0)


async def test_a_cue_that_hangs_costs_two_seconds_and_nothing_else() -> None:
    cue = HeldCue()
    rig = build_node_rig(cue=cue)
    cue.gate.shut = True

    call = asyncio.create_task(rig.announcements.announce(HOOK, _draft()))
    await finish(rig.clock, call, CUE_WAIT_S)

    assert call.result().status is EnvelopeStatus.OK
    assert [record.event for record in rig.audit.records] == [AuditEvent.QUEUED]
    assert (cue.gate.abandoned, rig.clock.sleepers) == (1, 0)


async def test_a_refused_admission_is_concluded_and_queues_nothing() -> None:
    rig = build_node_rig()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.SCOPE_MISSING)

    envelope = await rig.announcements.announce(HOOK, _draft())

    assert envelope == rig.guard.refusal
    assert [done.envelope for done in rig.guard.concluded] == [envelope]
    rig.guard.refusal = None
    assert await _waiting(rig) == []
    assert (rig.cue.cues, rig.audit.records) == ([], [])


async def test_the_hook_is_admitted_as_the_hook_whatever_the_adapter_wrote() -> None:
    rig = build_node_rig()
    mislabelled = call_context(automation_client(HOOKS), EntryPoint.FIND)

    await rig.announcements.announce(mislabelled, _draft())

    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [
        (EntryPoint.HOOK_ANNOUNCE, True)
    ]
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.HOOK_ANNOUNCE]
    assert [record.tool for record in rig.audit.records] == [EntryPoint.HOOK_ANNOUNCE]

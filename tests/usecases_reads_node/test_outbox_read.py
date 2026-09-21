"""A node's outbox read: only its own outbox, and untrusted words taint before they are handed over.

Each test of a refusal or of the taint guards a security rule and goes red when it is removed.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import ClientId
from haso_house.domain.node import NodeManifest
from haso_house.domain.outbox import AckResult, AnnouncementDraft, OutboxAck, OutboxItem
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TaintCause, TurnClaims
from haso_house.ports.application import ResourceRefusedError
from haso_house.ports.telemetry_events import LogLevel
from haso_house.testing.builders import clean_claims
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.memory_queue import InMemoryAnnouncementQueue
from haso_house.testing.recording_guard import RecordingCallGuard, RecordingTaintLedger
from haso_house.usecases.announcements import QUEUE_WAIT_S
from tests.usecases_reads_node.rig import (
    HOOKS,
    KITCHEN,
    LOUNGE,
    HeldQueue,
    NodeRig,
    as_kitchen,
    build_node_rig,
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
    ) -> ToolEnvelope:
        self.sweeps_at_conclusion.append(len(self._ledger.swept))
        return await super().conclude(ctx, envelope, started, tainted=tainted, text=text)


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
    await finish(clock, call, QUEUE_WAIT_S)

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

    (item,) = await rig.node.read_outbox(outside, rig.queue.uri_for(KITCHEN))
    await rig.node.hello(outside, NodeManifest("voice-node", "0.1.0", 1, 1))
    await rig.node.acknowledge(outside, OutboxAck(item.item_id, AckResult.SPOKEN))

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

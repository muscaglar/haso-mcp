"""Every entry point of the package asked the same three questions, one table each.

Is a call admitted and concluded once AS THE TOOL IT IS, whatever an adapter wrote? Does a refused
call leave everything alone? Is an answered read logged as counts and nothing else? The voice
reads and the node's housekeeping stand on two rigs; here they share ONE guard.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest

from haso_house.domain import (
    AckResult,
    AnnouncementDraft,
    CallContext,
    ContextDocument,
    EntityId,
    EntryPoint,
    FindRequest,
    NodeManifest,
    OutboxAck,
    OutboxItem,
    QueryKind,
    ReadQuery,
    ReasonCode,
    TargetSelector,
    ToolEnvelope,
)
from haso_house.ports import LogEvent, LogLevel, ReadSource, ResourceRefusedError
from haso_house.testing import Elm, RecordingCallGuard
from tests.usecases_reads_node.rig import (
    KITCHEN,
    NodeRig,
    ReadRig,
    as_kitchen,
    build_node_rig,
    build_read_rig,
)

PORCH = EntityId("light.hallway_porch")
MANIFEST = NodeManifest("voice-node", "0.1.0", contract_min=1, contract_max=1)
RESOURCES = {EntryPoint.RESOURCE_CONTEXT, EntryPoint.RESOURCE_OUTBOX}
"""Reads that answer with content, so a refusal has no envelope to travel in: it is raised."""


@dataclass(slots=True)
class Stage:
    """Both rigs behind one guard, with one announcement waiting for the kitchen."""

    read: ReadRig
    node: NodeRig
    item: OutboxItem

    @property
    def guard(self) -> RecordingCallGuard:
        return self.read.guard

    def touched(self) -> dict[str, object]:
        """Whatever a call looked at, fetched, logged, tainted or wrote; empty when it did not."""
        read, node = self.read, self.node
        traces: dict[str, object] = {
            "pictures of the house": read.view.taken,
            "searches": read.lookup.searched,
            "resolutions": read.lookup.resolved,
            "recorder reads": read.link.asked,
            "events": [*read.telemetry.events, *node.telemetry.events],
            "metrics": node.telemetry.metrics,
            "taint sweeps": node.taint.swept,
            "audit records": node.audit.records,
            "acknowledgements": node.queue.acks,
        }
        return {name: trace for name, trace in traces.items() if trace}


async def _stage() -> Stage:
    read = build_read_rig()
    node = build_node_rig(guard=read.guard)
    item = await node.queue.enqueue(AnnouncementDraft(KITCHEN, "Dinner is ready."))
    return Stage(read, node, item)


def _state_of(*entity_ids: EntityId) -> ReadQuery:
    return ReadQuery(QueryKind.STATE, TargetSelector(entity_ids=entity_ids))


def _document(document: ContextDocument) -> Call:
    return lambda stage, ctx: stage.read.service.context_document(ctx, document)


type Call = Callable[[Stage, CallContext], Awaitable[object]]

CALLS: dict[str, tuple[EntryPoint, int, Call]] = {
    "find": (
        EntryPoint.FIND,
        1,
        lambda stage, ctx: stage.read.service.find(ctx, FindRequest(query="lamp")),
    ),
    "query": (
        EntryPoint.QUERY,
        1,
        lambda stage, ctx: stage.read.service.query(ctx, _state_of(Elm.kitchen_ceiling)),
    ),
    # The persona stands for both texts the owner wrote: the quirks take the very same way.
    "persona": (EntryPoint.RESOURCE_CONTEXT, 0, _document(ContextDocument.PERSONA)),
    "house_map": (EntryPoint.RESOURCE_CONTEXT, 1, _document(ContextDocument.HOUSE_MAP)),
    "node_hello": (
        EntryPoint.NODE_HELLO,
        0,
        lambda stage, ctx: stage.node.announcements.hello(ctx, MANIFEST),
    ),
    "outbox": (
        EntryPoint.RESOURCE_OUTBOX,
        0,
        lambda stage, ctx: stage.node.announcements.read_outbox(
            ctx, stage.node.queue.uri_for(KITCHEN)
        ),
    ),
    "outbox_ack": (
        EntryPoint.OUTBOX_ACK,
        0,
        lambda stage, ctx: stage.node.announcements.acknowledge(
            ctx, OutboxAck(stage.item.item_id, AckResult.SPOKEN)
        ),
    ),
}
"""One ordinary call of every entry point: its tool, how often it looks at the house, the call."""

every_call = pytest.mark.parametrize("name", list(CALLS))


@every_call
async def test_a_call_is_admitted_charged_and_concluded_once_as_the_tool_it_is(name: str) -> None:
    tool, pictures, call = CALLS[name]
    stage = await _stage()

    answer = await call(stage, as_kitchen(EntryPoint.ACT))  # what an adapter wrote is not trusted

    assert [(ctx.tool, charge) for ctx, charge in stage.guard.admitted] == [(tool, True)], (
        "the scope that was checked is not the scope of this tool"
    )
    (done,) = stage.guard.concluded
    served = answer if isinstance(answer, ToolEnvelope) else ToolEnvelope.ok()
    assert (done.ctx.tool, done.envelope) == (tool, served)
    assert (done.tainted, done.text) == (None, None), "a read says nothing of a turn"
    assert stage.read.view.taken == pictures, "one picture of the house per call, if any"
    assert all(record.tool is tool for record in stage.node.audit.records)


REFUSALS = [
    ToolEnvelope.because(ReasonCode.CLIENT_SUSPENDED),
    ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2}),
]
"""A bare refusal, and one that carries detail. WHICH refusal a call meets is the guard's
business (tests/admission_limits): no use case here looks at the reason."""


@pytest.mark.parametrize("refusal", REFUSALS, ids=lambda refusal: str(refusal.reason))
@every_call
async def test_a_refused_call_is_concluded_once_with_the_refusal_and_touches_nothing(
    name: str, refusal: ToolEnvelope
) -> None:
    tool, _, call = CALLS[name]
    stage = await _stage()
    stage.guard.refusal = refusal

    answer: object
    try:
        answer = await call(stage, as_kitchen(tool))
    except ResourceRefusedError as refused:
        answer = refused.reason

    assert answer == (refusal.reason if tool in RESOURCES else refusal)
    assert [done.envelope for done in stage.guard.concluded] == [refusal]
    assert stage.touched() == {}
    assert await stage.node.waiting() == [stage.item], "a refused node still has its announcement"


@pytest.mark.parametrize("name", ["persona", "outbox"])
async def test_a_refusal_that_cannot_say_why_still_refuses_a_resource_read(name: str) -> None:
    tool, _, call = CALLS[name]
    stage = await _stage()
    stage.guard.refusal = ToolEnvelope.ok()  # a guard gone wrong: it refuses, and has no reason

    with pytest.raises(ResourceRefusedError) as refused:
        await call(stage, as_kitchen(tool))

    assert refused.value.reason is ReasonCode.SCOPE_MISSING
    assert stage.node.taint.swept == [], "nothing was delivered"


type Read = Callable[[ReadRig], Awaitable[object]]


def _query(kind: QueryKind, *entity_ids: EntityId, area: str | None = None) -> Read:
    selector = TargetSelector(entity_ids=entity_ids, area=area, domain="light" if area else None)
    return lambda rig: rig.service.query(as_kitchen(EntryPoint.QUERY), ReadQuery(kind, selector))


def _find(query: str) -> Read:
    return lambda rig: rig.service.find(as_kitchen(EntryPoint.FIND), FindRequest(query=query))


def _read(document: ContextDocument) -> Read:
    context = as_kitchen(EntryPoint.RESOURCE_CONTEXT)
    return lambda rig: rig.service.context_document(context, document)


EVERYTHING = -1
"""In place of a count: every entity the caller may read."""

ANSWERED: dict[str, tuple[Read, tuple[QueryKind | None, int, ReadSource] | None]] = {
    "a-hit": (_find("kitchen ceiling"), (None, 1, ReadSource.MIRROR)),
    "a-miss": (_find("submarine"), (None, 0, ReadSource.MIRROR)),
    "the-mirror": (
        _query(QueryKind.SUMMARY, area="kitchen"),
        (QueryKind.SUMMARY, 3, ReadSource.MIRROR),
    ),
    "a-hidden-id": (
        _query(QueryKind.WHEN_WAS, Elm.front_door),
        (QueryKind.WHEN_WAS, 0, ReadSource.MIRROR),
    ),
    "history": (_query(QueryKind.WHEN_WAS, PORCH), (QueryKind.WHEN_WAS, 1, ReadSource.HISTORY)),
    "statistics": (
        _query(QueryKind.MIN_MAX_AVG, Elm.kitchen_temperature, PORCH),
        (QueryKind.MIN_MAX_AVG, 2, ReadSource.STATISTICS),
    ),
    "the-house-map": (_read(ContextDocument.HOUSE_MAP), (None, EVERYTHING, ReadSource.MIRROR)),
    "an-owner-written-text": (_read(ContextDocument.PERSONA), None),
}
"""A read, and the (kind, entities, source) it is logged with; None where it is no read of the
house at all. The hidden id is counted as nothing BEFORE any recorder is asked."""


@pytest.mark.parametrize("name", list(ANSWERED))
async def test_an_answered_read_is_logged_as_a_kind_a_count_and_a_source(name: str) -> None:
    read, logged = ANSWERED[name]
    rig = build_read_rig()
    readable = len(rig.view.snapshot().entities) - len(rig.policy.unreadable)

    await read(rig)

    answered = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert rig.telemetry.events == answered, "a read logs this one event and no other"
    if logged is None:
        assert answered == []
        return
    kind, entities, source = logged
    (event,) = answered
    assert event.level is LogLevel.DEBUG
    assert dict(event.fields) == {
        "kind": kind,
        "entities": readable if entities == EVERYTHING else entities,
        "source": source,
    }

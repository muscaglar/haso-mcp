"""How far one `query` reaches: the caller's own room when it names nothing, and 8 entities.

A question with no target is schema-valid (`kind` alone is required) and means the caller's own
room, which comes from its KEY. And however many entities a description matches, one answer
lists at most `MAX_QUERY_ENTITIES` of them and says so; only a `summary`, which counts instead
of listing, covers them all. The recorder side of that bound is in
`test_query_recorder_limits.py`.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from haso_house.domain.actions import TargetSelector
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import AreaId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.readings import MAX_QUERY_ENTITIES, QueryKind, ReadQuery
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import call_context, make_entity, voice_client
from tests.usecases_reads_node.rig import ReadRig, as_kitchen, build_read_rig

QUERY = as_kitchen(EntryPoint.QUERY)


def _about(kind: QueryKind, area: str) -> ReadQuery:
    return ReadQuery(kind, TargetSelector(area=area))


def _rows(envelope: ToolEnvelope) -> JsonValue:
    assert envelope.detail is not None
    return envelope.detail["rows"]


async def _ask(rig: ReadRig, query: ReadQuery) -> ToolEnvelope:
    return await rig.service.query(QUERY, query)


async def test_a_question_about_nothing_in_particular_is_about_the_callers_own_room() -> None:
    rig = build_read_rig()

    unnamed = await _ask(rig, ReadQuery(QueryKind.SUMMARY, TargetSelector()))
    asked_as_words = list(rig.lookup.resolved)
    named = await _ask(rig, _about(QueryKind.SUMMARY, "kitchen"))

    assert unnamed.status is EnvelopeStatus.OK, "the published schema asks for a kind and no more"
    assert json.dumps(unnamed.to_wire()) == json.dumps(named.to_wire())
    assert asked_as_words == [], (
        "the room comes from the key, by id: as WORDS an area id could name another room"
    )


async def test_the_callers_own_room_is_filtered_like_anything_else() -> None:
    rig = build_read_rig()
    study_node = call_context(voice_client("study-node", area="study"), EntryPoint.QUERY)
    assert rig.view.snapshot().entities_in(AreaId("study")), "the study is not empty"

    hidden = await rig.service.query(study_node, ReadQuery(QueryKind.STATE, TargetSelector()))
    unknown = await _ask(rig, _about(QueryKind.STATE, "orangery"))

    assert hidden.reason is ReasonCode.NO_MATCH
    assert json.dumps(hidden.to_wire()) == json.dumps(unknown.to_wire())


@pytest.mark.parametrize("area", [None, "shed"])
async def test_a_caller_without_a_room_the_house_knows_asks_about_nothing(area: str | None) -> None:
    rig = build_read_rig()
    nowhere = None if area is None else AreaId(area)
    roomless = call_context(replace(voice_client("shed-node"), area=nowhere), EntryPoint.QUERY)

    envelope = await rig.service.query(roomless, ReadQuery(QueryKind.SUMMARY, TargetSelector()))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert rig.link.asked == []


def _crowd_the_kitchen(rig: ReadRig, sensors: int) -> list[str]:
    """Add readable sensors to the kitchen; returns every kitchen id the caller may read."""
    for number in range(sensors):
        rig.house.add_entity(make_entity(f"sensor.kitchen_probe_{number:02}", area="kitchen"), "1")
    snapshot = rig.sync()
    kitchen = {entity.entity_id for entity in snapshot.entities_in(AreaId("kitchen"))}
    return sorted(kitchen - rig.policy.unreadable)


@pytest.mark.parametrize("kind", [QueryKind.STATE, QueryKind.LAST_CHANGED])
async def test_a_mirror_answer_lists_eight_entities_at_most_and_says_when_it_was_cut(
    kind: QueryKind,
) -> None:
    rig = build_read_rig()
    readable = _crowd_the_kitchen(rig, sensors=30)
    assert len(readable) > 30

    envelope = await _ask(rig, _about(kind, "kitchen"))

    assert envelope.detail is not None
    assert envelope.detail["truncated"] is True
    rows = _rows(envelope)
    assert isinstance(rows, list)
    assert MAX_QUERY_ENTITIES == 8, "the limit the contract documents"
    assert [row["entity_id"] for row in rows if isinstance(row, dict)] == readable[:8], (
        "the first eight by entity id, so that the same question gets the same answer"
    )
    (answered,) = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert answered.fields["entities"] == 8


@pytest.mark.parametrize(("sensors", "cut"), [(1, False), (2, True)])
async def test_exactly_eight_entities_are_not_a_cut_answer(sensors: int, cut: bool) -> None:
    rig = build_read_rig()
    readable = _crowd_the_kitchen(rig, sensors)
    assert len(readable) == 7 + sensors

    envelope = await _ask(rig, _about(QueryKind.STATE, "kitchen"))

    assert envelope.detail is not None
    assert set(envelope.detail) == ({"kind", "rows", "truncated"} if cut else {"kind", "rows"})


async def test_a_summary_stays_an_aggregate_of_everything_the_caller_may_read() -> None:
    rig = build_read_rig()
    readable = _crowd_the_kitchen(rig, sensors=30)

    envelope = await _ask(rig, _about(QueryKind.SUMMARY, "kitchen"))

    assert envelope.detail is not None
    assert set(envelope.detail) == {"kind", "rows"}, "a count is not a list: nothing was cut"
    rows = _rows(envelope)
    assert isinstance(rows, list)
    counted = sum(
        sum(number for number in row["counts"].values() if isinstance(number, int))
        for row in rows
        if isinstance(row, dict) and isinstance(row["counts"], dict)
    )
    assert counted == len(readable)

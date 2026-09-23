"""`query` from the mirror: state, last_changed and summary never touch the recorder.

What a caller may not read is dropped before anything is looked at, and an id it NAMED but may
not read is answered exactly like an id that does not exist. The second half is the question's
reach: what a question with no target means, and how many entities one answer may list.
Admission, refusal and the log line are in `test_admission_and_telemetry.py`.
"""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import cycle

import pytest

from haso_house.domain import (
    MAX_QUERY_ENTITIES,
    AreaId,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    JsonValue,
    QueryKind,
    ReadQuery,
    ReasonCode,
    TargetSelector,
    ToolEnvelope,
    say_for,
)
from haso_house.ports import LogEvent
from haso_house.resolver import TargetResolver
from haso_house.testing import ELM_EPOCH, Elm, call_context, make_entity, voice_client
from haso_house.usecases import ReadService
from tests.usecases_reads_node.rig import PERSONA, QUIRKS, ReadRig, as_kitchen, build_read_rig

QUERY = as_kitchen(EntryPoint.QUERY)
MIRROR_KINDS = [QueryKind.STATE, QueryKind.LAST_CHANGED, QueryKind.SUMMARY]
NO_SUCH_LIGHT = EntityId("light.no_such_light")


def _about(kind: QueryKind, *entity_ids: EntityId, area: str | None = None) -> ReadQuery:
    return ReadQuery(kind, TargetSelector(entity_ids=entity_ids, area=area))


def _rows(envelope: ToolEnvelope) -> JsonValue:
    assert envelope.detail is not None
    return envelope.detail["rows"]


def _column(envelope: ToolEnvelope, key: str) -> set[str]:
    rows = _rows(envelope)
    assert isinstance(rows, list)
    return {str(row[key]) for row in rows if isinstance(row, dict)}


async def _ask(rig: ReadRig, query: ReadQuery) -> ToolEnvelope:
    return await rig.service.query(QUERY, query)


async def test_state_rows_have_the_documented_shape_and_a_unit_only_when_there_is_one() -> None:
    rig = build_read_rig()
    rig.house.set_state(Elm.kitchen_temperature, "20.5", unit_of_measurement="°C")
    rig.sync()

    envelope = await _ask(
        rig, _about(QueryKind.STATE, Elm.kitchen_temperature, Elm.kitchen_ceiling)
    )

    assert envelope.to_wire() == {
        "contract": 1,
        "status": "ok",
        "detail": {
            "kind": "state",
            "rows": [
                {
                    "entity_id": "sensor.kitchen_temperature",
                    "name": "Kitchen Temperature",
                    "state": "20.5",
                    "unit": "°C",
                },
                {"entity_id": "light.kitchen_ceiling", "name": "Kitchen Ceiling", "state": "off"},
            ],
        },
    }


async def test_last_changed_rows_have_the_documented_shape() -> None:
    rig = build_read_rig()

    envelope = await _ask(rig, _about(QueryKind.LAST_CHANGED, Elm.kitchen_ceiling))

    assert envelope.detail == {
        "kind": "last_changed",
        "rows": [
            {
                "entity_id": "light.kitchen_ceiling",
                "name": "Kitchen Ceiling",
                "state": "off",
                "last_changed": ELM_EPOCH.isoformat(),
            }
        ],
    }


async def test_summary_rows_count_states_per_domain_of_what_the_caller_may_read() -> None:
    rig = build_read_rig()
    rig.house.set_state(EntityId("light.kitchen_counter"), "on")
    rig.sync()

    envelope = await _ask(rig, _about(QueryKind.SUMMARY, area="kitchen"))

    assert envelope.detail == {
        "kind": "summary",
        "rows": [
            {"domain": "binary_sensor", "counts": {"off": 1, "on": 1}},
            {"domain": "button", "counts": {"unknown": 1}},
            {"domain": "light", "counts": {"off": 2, "on": 1}},
            {"domain": "media_player", "counts": {"idle": 1}},
            {"domain": "scene", "counts": {"unknown": 1}},
            {"domain": "sensor", "counts": {"0.0": 1, "20.5": 1}},
            {"domain": "switch", "counts": {"off": 1}},
            {"domain": "update", "counts": {"off": 1}},
        ],
    }


async def test_a_summary_never_counts_what_the_caller_may_not_read() -> None:
    rig = build_read_rig()

    envelope = await _ask(rig, _about(QueryKind.SUMMARY, area="hallway"))

    domains = _column(envelope, "domain")
    assert "lock" not in domains
    assert "alarm_control_panel" not in domains
    assert "light" in domains


@pytest.mark.parametrize("kind", MIRROR_KINDS)
async def test_the_mirror_kinds_are_answered_without_any_recorder_access(kind: QueryKind) -> None:
    rig = build_read_rig()

    envelope = await _ask(rig, _about(kind, area="kitchen"))

    assert envelope.status is EnvelopeStatus.OK
    assert rig.link.asked == [], "a mirror question reached Home Assistant"


async def test_an_entity_the_mirror_has_no_state_for_has_null_state_and_change() -> None:
    rig = build_read_rig()
    snapshot = rig.view.snapshot()
    rig.view.replace(type(snapshot).build(
        entities=snapshot.entities.values(), areas=snapshot.areas.values(), states=(),
        synced_at=snapshot.synced_at, connection_id=snapshot.connection_id,
    ))  # fmt: skip

    state = await _ask(rig, _about(QueryKind.STATE, Elm.kitchen_ceiling))
    changed = await _ask(rig, _about(QueryKind.LAST_CHANGED, Elm.kitchen_ceiling))
    summary = await _ask(rig, _about(QueryKind.SUMMARY, Elm.kitchen_ceiling))

    named = {"entity_id": "light.kitchen_ceiling", "name": "Kitchen Ceiling"}
    assert _rows(state) == [named | {"state": None}]
    assert _rows(changed) == [named | {"state": None, "last_changed": None}]
    assert _rows(summary) == [{"domain": "light", "counts": {"unknown": 1}}]


HIDDEN = [Elm.front_door, "camera.driveway", "device_tracker.resident_phone"]
EVERY_KIND_ABOUT_ONE_OF_THEM = list(zip(QueryKind, cycle(HIDDEN), strict=False))


@pytest.mark.parametrize(("kind", "hidden"), EVERY_KIND_ABOUT_ONE_OF_THEM)
async def test_a_named_lock_camera_or_tracker_is_answered_like_an_id_that_does_not_exist(
    kind: QueryKind, hidden: str
) -> None:
    # What is hidden is the scripted policy's answer here, so the KINDS are what this use case
    # could tell apart: every one of them is asked, about the three in turn.
    rig = build_read_rig()
    assert EntityId(hidden) in rig.view.snapshot().entities

    refused = await _ask(rig, _about(kind, EntityId(hidden)))
    absent = await _ask(rig, _about(kind, NO_SUCH_LIGHT))

    assert (refused.status, refused.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert json.dumps(refused.to_wire()) == json.dumps(absent.to_wire()), "byte for byte"
    assert refused.say == say_for(ReasonCode.NO_MATCH)
    assert rig.link.asked == [], "nothing is fetched for an entity the caller may not read"


@pytest.mark.parametrize("resolver", ["the double", "the real resolver"])
async def test_a_hidden_id_beside_a_readable_one_cannot_be_told_from_a_missing_one(
    resolver: str,
) -> None:
    # The rule leans on the resolver answering an unknown id with NO entity at all. A resolver
    # that returned the ids it did know would turn "absent" into a partial answer, and the
    # difference from "hidden" into an existence oracle: so the real one is asked as well.
    rig = build_read_rig()
    service = rig.service if resolver == "the double" else _over_the_real_resolver(rig)
    beside_hidden = _about(QueryKind.STATE, Elm.kitchen_ceiling, Elm.front_door)
    beside_absent = _about(QueryKind.STATE, Elm.kitchen_ceiling, NO_SUCH_LIGHT)

    with_hidden = await service.query(QUERY, beside_hidden)
    with_absent = await service.query(QUERY, beside_absent)
    alone = await service.query(QUERY, _about(QueryKind.STATE, Elm.kitchen_ceiling))

    assert alone.status is EnvelopeStatus.OK, "the readable one is answered when asked for alone"
    assert with_hidden.reason is ReasonCode.NO_MATCH, "a partial answer would prove the lock exists"
    assert json.dumps(with_hidden.to_wire()) == json.dumps(with_absent.to_wire())


def _over_the_real_resolver(rig: ReadRig) -> ReadService:
    lookup = TargetResolver(rig.clock, rig.telemetry)
    return ReadService(
        rig.guard, rig.view, lookup, rig.policy, rig.recorder, rig.clock, rig.telemetry,
        persona=PERSONA, quirks=QUIRKS,
    )  # fmt: skip


async def test_a_described_selector_silently_loses_what_the_caller_may_not_read() -> None:
    rig = build_read_rig()

    envelope = await _ask(rig, _about(QueryKind.STATE, area="hallway"))

    ids = _column(envelope, "entity_id")
    assert EntityId("light.hallway_porch") in ids
    assert not ids & rig.policy.unreadable
    assert Elm.front_door not in ids


async def test_an_area_the_caller_may_not_read_at_all_is_a_miss_like_an_unknown_area() -> None:
    rig = build_read_rig()

    out_of_scope = await _ask(rig, _about(QueryKind.STATE, area="study"))
    unknown = await _ask(rig, _about(QueryKind.STATE, area="orangery"))

    assert out_of_scope.reason is ReasonCode.NO_MATCH
    assert json.dumps(out_of_scope.to_wire()) == json.dumps(unknown.to_wire())


async def test_the_callers_room_comes_from_its_key_when_the_selector_names_no_area() -> None:
    rig = build_read_rig()

    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, TargetSelector(domain="light")))

    assert _column(envelope, "entity_id") == {
        "light.kitchen_ceiling",
        "light.kitchen_counter",
        "light.kitchen_table",
    }


async def test_an_unsynced_house_is_unavailable_and_concluded() -> None:
    rig = build_read_rig()
    rig.view.replace(None)

    envelope = await _ask(rig, _about(QueryKind.STATE, Elm.kitchen_ceiling))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_NOT_SYNCED,
    )
    assert rig.lookup.resolved == []
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_a_question_about_nothing_in_particular_is_about_the_callers_own_room() -> None:
    rig = build_read_rig()

    unnamed = await _ask(rig, ReadQuery(QueryKind.SUMMARY, TargetSelector()))
    asked_as_words = list(rig.lookup.resolved)
    named = await _ask(rig, _about(QueryKind.SUMMARY, area="kitchen"))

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
    unknown = await _ask(rig, _about(QueryKind.STATE, area="orangery"))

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

    envelope = await _ask(rig, _about(kind, area="kitchen"))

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


@pytest.mark.parametrize(("sensors", "cut"), [(8, False), (9, True)])
async def test_exactly_eight_entities_are_not_a_cut_answer(sensors: int, cut: bool) -> None:
    rig = build_read_rig()
    there = [i for i in _crowd_the_kitchen(rig, 0) if i.startswith("sensor.")]
    readable = _crowd_the_kitchen(rig, sensors - len(there))
    assert len([i for i in readable if i.startswith("sensor.")]) == sensors

    selector = TargetSelector(area="kitchen", domain="sensor")  # the room itself holds more
    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, selector))

    assert envelope.detail is not None
    assert set(envelope.detail) == ({"kind", "rows", "truncated"} if cut else {"kind", "rows"})


async def test_a_summary_stays_an_aggregate_of_everything_the_caller_may_read() -> None:
    rig = build_read_rig()
    readable = _crowd_the_kitchen(rig, sensors=30)

    envelope = await _ask(rig, _about(QueryKind.SUMMARY, area="kitchen"))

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

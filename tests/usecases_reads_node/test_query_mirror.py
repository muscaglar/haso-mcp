"""`query` from the mirror: what the rows of state, last_changed and summary hold.

An id the caller NAMED but may not read, beside one it may, is answered exactly like an id that
does not exist. The second half is the question's reach: what a question with no target means,
and how many entities one answer may list. A single hidden id is in tests/e2e/test_red_team.py;
admission, refusal and the log line are in `test_admission_and_telemetry.py`.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    SPOKEN_OFF,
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
)
from haso_house.resolver import TargetResolver
from haso_house.testing import ELM_EPOCH, Elm, call_context, make_entity, voice_client
from haso_house.usecases import ReadService
from tests.usecases_reads_node.rig import PERSONA, QUIRKS, ReadRig, as_kitchen, build_read_rig

QUERY = as_kitchen(EntryPoint.QUERY)
NO_SUCH_LIGHT = EntityId("light.no_such_light")


def _about(kind: QueryKind, *entity_ids: EntityId, area: str | None = None) -> ReadQuery:
    return ReadQuery(kind, TargetSelector(entity_ids=entity_ids, area=area))


def _rows(envelope: ToolEnvelope) -> JsonValue:
    assert envelope.detail is not None
    return envelope.detail["rows"]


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
            "total": 2,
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
        "total": 1,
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
            {"domain": "sensor", "counts": {"a number": 2}},
            {"domain": "switch", "counts": {"off": 1}},
            {"domain": "update", "counts": {"off": 1}},
        ],
    }


async def test_a_group_is_not_counted_beside_its_lamps() -> None:
    # "How many lights are on?" Three lamps in one group are three, not four.
    rig = build_read_rig()
    lamps = [EntityId(f"light.kitchen_spot_{number}") for number in range(3)]
    for lamp in lamps:
        rig.house.add_entity(make_entity(lamp, area="kitchen"), "on")
    group = make_entity("light.kitchen_spots", area="kitchen", platform="group")
    rig.house.add_entity(group, "on", entity_id=lamps)
    both = make_entity("light.kitchen_all", area="kitchen", platform="group")
    rig.house.add_entity(both, "on", entity_id=[group.entity_id, Elm.kitchen_counter])
    beyond = make_entity("light.kitchen_beyond", area="kitchen", platform="group")
    rig.house.add_entity(beyond, "on", entity_id=["light.study_desk", "light.no_such_light"])
    rig.sync()

    envelope = await _ask(rig, _about(QueryKind.SUMMARY, area="kitchen"))

    counts = {row["domain"]: row["counts"] for row in _all_rows(envelope)}
    # The one whose members are not counted here stands for itself: nothing else tells of it.
    assert counts["light"] == {"off": 3, "on": 4}
    assert counts["scene"] == {"unknown": 1}, "a scene lists lights too, and is none of them"


async def test_readings_and_times_are_counted_as_what_they_are_and_not_one_by_one() -> None:
    rig = build_read_rig()
    for number in range(400):
        sensor = make_entity(f"sensor.kitchen_probe_{number}", area="kitchen")
        rig.house.add_entity(sensor, f"{number / 7:.2f}")
    for number, at in enumerate(("2026-03-02T07:30:00+00:00", "2026-03-04", "07:30:00")):
        rig.house.add_entity(make_entity(f"sensor.kitchen_at_{number}", area="kitchen"), at)
    rig.house.add_entity(make_entity("sensor.kitchen_washer", area="kitchen"), "rinsing")
    rig.sync()

    envelope = await _ask(rig, _about(QueryKind.SUMMARY, area="kitchen"))

    counts = {row["domain"]: row["counts"] for row in _all_rows(envelope)}
    assert counts["sensor"] == {"a number": 402, "a time": 3, "rinsing": 1}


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
        persona=PERSONA, quirks=QUIRKS, vocabulary=rig.vocabulary, spoken=SPOKEN_OFF,
    )  # fmt: skip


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


@pytest.mark.parametrize(("sensors", "cut"), [(8, False), (9, True)])
async def test_exactly_eight_entities_are_not_a_cut_answer(sensors: int, cut: bool) -> None:
    rig = build_read_rig()
    there = [i for i in _crowd_the_kitchen(rig, 0) if i.startswith("sensor.")]
    readable = _crowd_the_kitchen(rig, sensors - len(there))
    assert len([i for i in readable if i.startswith("sensor.")]) == sensors

    selector = TargetSelector(area="kitchen", domain="sensor")  # the room itself holds more
    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, selector))

    assert envelope.detail is not None
    keys = {"kind", "rows", "total"}
    assert set(envelope.detail) == (keys | {"truncated"} if cut else keys)
    assert envelope.detail["total"] == sensors, "how many there are, whether or not all are listed"


TWELVE = [f"light.kitchen_spot_{number:02}" for number in range(12)]


def _light_the_last_two(rig: ReadRig) -> None:
    """Twelve more lights in the kitchen, of which the last two by entity id are on."""
    for spot in TWELVE:
        rig.house.add_entity(
            make_entity(spot, area="kitchen"), "on" if spot in TWELVE[-2:] else "off"
        )
    rig.sync()


@pytest.mark.parametrize("kind", [QueryKind.STATE, QueryKind.LAST_CHANGED])
async def test_which_lights_are_on_is_answered_with_all_that_are(kind: QueryKind) -> None:
    # The first eight by entity id are all off. "None of them is on" was the answer.
    rig = build_read_rig()
    _light_the_last_two(rig)
    lights = TargetSelector(area="kitchen", domain="light")

    envelope = await _ask(rig, ReadQuery(kind, lights, state="on"))

    assert envelope.detail is not None
    assert [row["entity_id"] for row in _all_rows(envelope)] == TWELVE[-2:]
    assert (envelope.detail["total"], "truncated" in envelope.detail) == (2, False)


async def test_a_cut_answer_lists_what_is_on_before_what_is_not() -> None:
    rig = build_read_rig()
    _light_the_last_two(rig)
    lights = TargetSelector(area="kitchen", domain="light")

    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, lights))

    assert envelope.detail is not None
    rows = _all_rows(envelope)
    assert [row["entity_id"] for row in rows][:2] == TWELVE[-2:]
    assert [row["state"] for row in rows] == ["on"] * 2 + ["off"] * 6
    assert (envelope.detail["total"], envelope.detail["truncated"]) == (15, True)


async def test_none_of_them_is_on_is_an_answer_and_no_miss() -> None:
    rig = build_read_rig()
    lights = TargetSelector(area="kitchen", domain="light")

    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, lights, state="on"))

    assert envelope.detail == {"kind": "state", "rows": [], "total": 0}


async def test_a_named_entity_is_answered_whatever_state_was_asked_for() -> None:
    # "Is the kitchen ceiling on?" It is off, which is the answer: not that there is no such light.
    rig = build_read_rig()
    asked = TargetSelector(entity_ids=(Elm.kitchen_ceiling,))

    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, asked, state="on"))

    assert [row["state"] for row in _all_rows(envelope)] == ["off"]


async def test_the_total_counts_nothing_the_caller_may_not_read() -> None:
    rig = build_read_rig()
    everywhere = TargetSelector(area="*", domain="light")
    hidden = [i for i in rig.policy.unreadable if i.startswith("light.")]
    all_lights = [i for i in rig.view.snapshot().entities if i.startswith("light.")]

    envelope = await _ask(rig, ReadQuery(QueryKind.STATE, everywhere))

    assert hidden, "the bedroom's and the study's are out of reach"
    assert envelope.detail is not None
    assert envelope.detail["total"] == len(all_lights) - len(hidden)


def _all_rows(envelope: ToolEnvelope) -> Any:
    assert envelope.detail is not None
    return envelope.detail["rows"]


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

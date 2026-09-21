"""`query` from the mirror: state, last_changed and summary never touch the recorder.

Also here: what a caller may not read is dropped before anything is looked at, and an id it
NAMED but may not read is answered exactly like an id that does not exist. What a question
with no target means, and how many entities one answer may list, is in `test_query_reach.py`.
"""

from __future__ import annotations

import json

import pytest

from haso_house.domain.actions import TargetSelector
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.phrases import say_for
from haso_house.domain.readings import QueryKind, ReadQuery
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import ReadSource
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import ELM_EPOCH
from tests.usecases_reads_node.rig import ReadRig, as_kitchen, build_read_rig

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
            {"domain": "binary_sensor", "counts": {"off": 1}},
            {"domain": "light", "counts": {"off": 2, "on": 1}},
            {"domain": "media_player", "counts": {"idle": 1}},
            {"domain": "scene", "counts": {"unknown": 1}},
            {"domain": "sensor", "counts": {"20.5": 1}},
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


@pytest.mark.parametrize(
    "hidden", [Elm.front_door, "camera.driveway", "device_tracker.resident_phone"]
)
@pytest.mark.parametrize("kind", list(QueryKind))
async def test_a_named_lock_camera_or_tracker_is_answered_like_an_id_that_does_not_exist(
    kind: QueryKind, hidden: str
) -> None:
    rig = build_read_rig()
    assert EntityId(hidden) in rig.view.snapshot().entities

    refused = await _ask(rig, _about(kind, EntityId(hidden)))
    absent = await _ask(rig, _about(kind, NO_SUCH_LIGHT))

    assert (refused.status, refused.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert json.dumps(refused.to_wire()) == json.dumps(absent.to_wire()), "byte for byte"
    assert refused.say == say_for(ReasonCode.NO_MATCH)
    assert rig.link.asked == [], "nothing is fetched for an entity the caller may not read"


async def test_a_hidden_id_beside_a_readable_one_cannot_be_told_from_a_missing_one() -> None:
    rig = build_read_rig()

    with_hidden = await _ask(rig, _about(QueryKind.STATE, Elm.kitchen_ceiling, Elm.front_door))
    with_absent = await _ask(rig, _about(QueryKind.STATE, Elm.kitchen_ceiling, NO_SUCH_LIGHT))

    assert with_hidden.reason is ReasonCode.NO_MATCH, "a partial answer would prove the lock exists"
    assert json.dumps(with_hidden.to_wire()) == json.dumps(with_absent.to_wire())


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


async def test_a_refused_admission_is_concluded_and_nothing_is_resolved() -> None:
    rig = build_read_rig()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2})

    envelope = await _ask(rig, _about(QueryKind.STATE, Elm.kitchen_ceiling))

    assert envelope == rig.guard.refusal
    assert [done.envelope for done in rig.guard.concluded] == [envelope]
    assert (rig.view.taken, rig.lookup.resolved, rig.link.asked) == (0, [], [])


async def test_query_is_admitted_as_query_whatever_the_adapter_wrote() -> None:
    rig = build_read_rig()

    await rig.service.query(
        as_kitchen(EntryPoint.NODE_HELLO), _about(QueryKind.STATE, Elm.kitchen_ceiling)
    )

    assert [ctx.tool for ctx, _ in rig.guard.admitted] == [EntryPoint.QUERY]
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.QUERY]
    assert rig.view.taken == 1, "one snapshot per call"


async def test_a_mirror_answer_and_a_miss_are_logged_with_kind_count_and_source() -> None:
    rig = build_read_rig()

    await _ask(rig, _about(QueryKind.SUMMARY, area="kitchen"))
    await _ask(rig, _about(QueryKind.WHEN_WAS, Elm.front_door))

    answered = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert [dict(event.fields) for event in answered] == [
        {"kind": QueryKind.SUMMARY, "entities": 7, "source": ReadSource.MIRROR},
        {"kind": QueryKind.WHEN_WAS, "entities": 0, "source": ReadSource.MIRROR},
    ]

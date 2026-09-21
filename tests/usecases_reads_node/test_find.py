"""`find`: deny by default, filter FIRST, and tell nobody what they may not know about."""

from __future__ import annotations

import json

import pytest

from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import EntityId
from haso_house.domain.phrases import say_for
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.resolution import FindRequest
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import ReadSource
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import Elm
from tests.usecases_reads_node.rig import as_kitchen, build_read_rig

FIND = as_kitchen(EntryPoint.FIND)


def _ids(envelope: ToolEnvelope) -> list[object]:
    assert envelope.detail is not None
    listed = envelope.detail["entities"]
    assert isinstance(listed, list)
    return [row["entity_id"] for row in listed if isinstance(row, dict)]


async def test_eight_better_ranked_unreadable_matches_cannot_push_a_readable_one_out() -> None:
    rig = build_read_rig()
    for number in range(1, 9):  # they sort, and so rank, ahead of the lounge lamp
        rig.house.add_entity(make_entity(f"light.a_lamp_{number}", area="study", name="Lamp"))
    hidden = {EntityId(f"light.a_lamp_{number}") for number in range(1, 9)}
    rig.sync()
    assert hidden <= rig.policy.unreadable

    envelope = await rig.service.find(FIND, FindRequest(query="lamp", limit=8))

    assert envelope.status is EnvelopeStatus.OK
    assert _ids(envelope) == [Elm.lounge_lamp], "a full page of unreadable hits pushed it out"
    assert envelope.detail is not None
    assert envelope.detail["total"] == 1, "total counted something the caller may not know about"
    assert envelope.detail["truncated"] is False
    (searched,) = rig.lookup.searched
    assert not hidden & set(searched), "the lookup was handed entities the caller may not read"
    assert not rig.policy.unreadable & set(searched)


async def test_the_lookup_is_handed_every_readable_entity_and_nothing_else() -> None:
    rig = build_read_rig()
    snapshot = rig.view.snapshot()

    await rig.service.find(FIND, FindRequest())

    (searched,) = rig.lookup.searched
    assert set(searched) == set(snapshot.entities) - rig.policy.unreadable
    assert list(searched) == sorted(searched), "a stable order, whatever the mirror's is"


@pytest.mark.parametrize("domain", ["lock", "camera", "device_tracker"])
async def test_a_lock_a_camera_and_a_device_tracker_are_never_listed(domain: str) -> None:
    rig = build_read_rig()

    hidden = await rig.service.find(FIND, FindRequest(domain=domain))
    absent = await rig.service.find(FIND, FindRequest(domain="teleporter"))

    assert hidden.status is EnvelopeStatus.MISS
    assert hidden.reason is ReasonCode.NO_MATCH
    assert json.dumps(hidden.to_wire()) == json.dumps(absent.to_wire()), "out of reach == absent"


async def test_naming_the_front_door_finds_neither_its_lock_nor_its_release() -> None:
    rig = build_read_rig()
    assert {Elm.front_door, Elm.door_release} <= set(rig.view.snapshot().entities)

    envelope = await rig.service.find(FIND, FindRequest(query="front door"))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)


async def test_a_hit_has_exactly_the_documented_shape() -> None:
    rig = build_read_rig()

    envelope = await rig.service.find(FIND, FindRequest(query="ceiling", area="kitchen"))

    assert envelope.to_wire() == {
        "contract": 1,
        "status": "ok",
        "detail": {
            "entities": [
                {
                    "entity_id": "light.kitchen_ceiling",
                    "name": "Kitchen Ceiling",
                    "area": "Kitchen",
                    "domain": "light",
                    "state": "off",
                }
            ],
            "total": 1,
            "truncated": False,
        },
    }
    assert envelope.say is None, "a complete success is silent; the model words the answer"


async def test_an_entity_without_an_area_or_a_state_is_listed_with_nulls() -> None:
    rig = build_read_rig()
    snapshot = rig.view.snapshot()
    states = {key: state for key, state in snapshot.states.items() if "outdoor" not in key}
    rig.view.replace(type(snapshot).build(
        entities=snapshot.entities.values(), areas=snapshot.areas.values(), states=states.values(),
        synced_at=snapshot.synced_at, connection_id=snapshot.connection_id,
    ))  # fmt: skip

    envelope = await rig.service.find(FIND, FindRequest(query="outdoor"))

    assert envelope.detail is not None
    assert envelope.detail["entities"] == [
        {
            "entity_id": "sensor.outdoor_temperature",
            "name": "Outdoor Temperature",
            "area": None,
            "domain": "sensor",
            "state": None,
        }
    ]


async def test_more_matches_than_the_limit_are_counted_and_said_to_be_cut() -> None:
    rig = build_read_rig()
    readable_lights = [
        entity_id
        for entity_id in rig.view.snapshot().entities
        if entity_id.startswith("light.") and entity_id not in rig.policy.unreadable
    ]

    envelope = await rig.service.find(FIND, FindRequest(domain="light", limit=2))

    assert envelope.detail is not None
    assert len(_ids(envelope)) == 2
    assert envelope.detail["total"] == len(readable_lights)
    assert envelope.detail["truncated"] is True


async def test_no_match_is_a_spoken_miss() -> None:
    rig = build_read_rig()

    envelope = await rig.service.find(FIND, FindRequest(query="submarine"))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert envelope.say == say_for(ReasonCode.NO_MATCH)
    assert envelope.detail is None


async def test_an_unsynced_house_is_unavailable_and_nothing_is_searched() -> None:
    rig = build_read_rig()
    rig.view.replace(None)

    envelope = await rig.service.find(FIND, FindRequest(query="lamp"))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_NOT_SYNCED,
    )
    assert rig.lookup.searched == []
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_a_refused_admission_is_concluded_and_nothing_else_happens() -> None:
    rig = build_read_rig()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.SCOPE_MISSING)

    envelope = await rig.service.find(FIND, FindRequest(query="lamp"))

    assert envelope == rig.guard.refusal
    assert [done.envelope for done in rig.guard.concluded] == [envelope]
    assert rig.view.taken == 0
    assert rig.lookup.searched == []
    assert rig.telemetry.events == []


async def test_every_call_is_admitted_charged_and_concluded_exactly_once() -> None:
    rig = build_read_rig()

    envelope = await rig.service.find(FIND, FindRequest(query="lamp"))

    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [(EntryPoint.FIND, True)]
    (done,) = rig.guard.concluded
    assert (done.envelope, done.tainted, done.text) == (envelope, None, None)
    assert rig.view.taken == 1, "one snapshot per call"


async def test_find_is_admitted_as_find_whatever_the_adapter_wrote() -> None:
    rig = build_read_rig()

    await rig.service.find(as_kitchen(EntryPoint.OUTBOX_ACK), FindRequest(query="lamp"))

    assert [ctx.tool for ctx, _ in rig.guard.admitted] == [EntryPoint.FIND], (
        "the scope that was checked is not the scope of this tool"
    )
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.FIND]


async def test_an_answer_is_logged_with_a_count_and_its_source() -> None:
    rig = build_read_rig()

    await rig.service.find(FIND, FindRequest(query="ceiling", area="kitchen"))
    await rig.service.find(FIND, FindRequest(query="submarine"))

    answered = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert [event.level for event in answered] == [LogLevel.DEBUG, LogLevel.DEBUG]
    assert [dict(event.fields) for event in answered] == [
        {"kind": None, "entities": 1, "source": ReadSource.MIRROR},
        {"kind": None, "entities": 0, "source": ReadSource.MIRROR},
    ]

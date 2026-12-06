"""`find`: what a hit lists. That it is filtered FIRST and counts nothing hidden is in tests/e2e.

Admission, refusal and the log line are in `test_admission_and_telemetry.py`, for every entry point.
"""

from __future__ import annotations

from haso_house.domain import EntryPoint, FindRequest
from tests.usecases_reads_node.rig import as_kitchen, build_read_rig

FIND = as_kitchen(EntryPoint.FIND)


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


async def test_nothing_found_is_an_empty_answer_with_no_words() -> None:
    rig = build_read_rig()

    envelope = await rig.service.find(FIND, FindRequest(query="no such thing"))

    # A `say` would be spoken at once, before the model, which may search again, answers.
    assert envelope.to_wire() == {
        "contract": 1,
        "status": "ok",
        "detail": {"entities": [], "total": 0, "truncated": False},
    }

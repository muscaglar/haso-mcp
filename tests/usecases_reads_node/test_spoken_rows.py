"""`find` and `query` with spoken forms: the words go beside the values, and change none of them.

Elm Cottage's clock stands at Monday 2 March 2026, 08:00 UTC, which is 08:00 in London (GMT), the
zone these rows are said in. The words themselves are pinned in tests/domain/test_spoken.py;
here, which field of which row gets them, and that a row with nothing to say is left as it was.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from haso_house.domain import (
    EntityId,
    EntryPoint,
    FindRequest,
    JsonValue,
    NumericSummary,
    QueryKind,
    ReadQuery,
    SpokenConfig,
    SpokenForms,
    TargetSelector,
)
from haso_house.testing import ELM_EPOCH, Elm
from tests.usecases_reads_node.rig import CannedRecorder, ReadRig, as_kitchen, build_read_rig

FIND, QUERY = as_kitchen(EntryPoint.FIND), as_kitchen(EntryPoint.QUERY)
SPOKEN = SpokenForms.of(SpokenConfig(), ZoneInfo("Europe/London"))
PORCH = EntityId("light.hallway_porch")
HOUR = 3600.0


async def _rows(rig: ReadRig, kind: QueryKind, *ids: EntityId, state: str = "on") -> JsonValue:
    query = ReadQuery(kind, TargetSelector(entity_ids=ids), state=state, period_hours=24)
    envelope = await rig.service.query(QUERY, query)
    assert envelope.detail is not None
    return envelope.detail["rows"]


def _warm_kitchen(rig: ReadRig) -> None:
    rig.house.set_state(Elm.kitchen_temperature, "20.3", unit_of_measurement="°C")
    rig.sync()


async def test_a_reading_in_a_unit_is_said_beside_its_state_and_an_on_or_off_is_not() -> None:
    rig = build_read_rig(spoken=SPOKEN)
    _warm_kitchen(rig)

    rows = await _rows(rig, QueryKind.STATE, Elm.kitchen_temperature, Elm.kitchen_ceiling)

    assert rows == [
        {
            "entity_id": "sensor.kitchen_temperature",
            "name": "Kitchen Temperature",
            "state": "20.3",  # exactly as Home Assistant has it
            "unit": "°C",
            "spoken": {"state": "twenty and a half degrees"},
        },
        {"entity_id": "light.kitchen_ceiling", "name": "Kitchen Ceiling", "state": "off"},
    ]


async def test_a_find_hit_says_its_reading_too() -> None:
    rig = build_read_rig(spoken=SPOKEN)
    _warm_kitchen(rig)

    envelope = await rig.service.find(FIND, FindRequest(query="kitchen temperature"))

    detail: Any = envelope.detail
    (hit,) = detail["entities"]
    assert hit == {
        "entity_id": "sensor.kitchen_temperature",
        "name": "Kitchen Temperature",
        "area": "Kitchen",
        "domain": "sensor",
        "state": "20.3",
        "spoken": {"state": "twenty and a half degrees"},
    }


async def test_a_timestamp_sensor_is_said_as_the_moment_it_holds() -> None:
    rig = build_read_rig(spoken=SPOKEN)
    rig.house.set_state(Elm.kitchen_temperature, "2026-03-03T06:58:00+00:00")
    rig.sync()

    rows = await _rows(rig, QueryKind.STATE, Elm.kitchen_temperature)

    assert rows == [
        {
            "entity_id": "sensor.kitchen_temperature",
            "name": "Kitchen Temperature",
            "state": "2026-03-03T06:58:00+00:00",
            "spoken": {"state": "tomorrow at two minutes to seven in the morning"},
        }
    ]


async def test_when_it_last_changed_is_said_as_the_houses_clock_and_calendar_show_it() -> None:
    rig = build_read_rig(spoken=SPOKEN)
    await rig.clock.advance(22 * HOUR + 58 * 60)  # Tuesday, 06:58
    rig.house.set_state(Elm.kitchen_ceiling, "on")
    await rig.clock.advance(HOUR)
    rig.sync()

    rows: Any = await _rows(rig, QueryKind.LAST_CHANGED, Elm.kitchen_ceiling)
    (row,) = rows

    assert row == {
        "entity_id": "light.kitchen_ceiling",
        "name": "Kitchen Ceiling",
        "state": "on",
        "last_changed": "2026-03-03T06:58:00+00:00",
        "spoken": {"last_changed": "today at two minutes to seven in the morning"},
    }


async def test_when_it_was_on_is_a_moment_and_for_how_long_a_duration() -> None:
    rig = build_read_rig(spoken=SPOKEN)
    await rig.clock.advance(HOUR)
    rig.house.set_state(PORCH, "on")  # 09:00, and still on at 10:30
    await rig.clock.advance(1.5 * HOUR)
    rig.sync()

    when = await _rows(rig, QueryKind.WHEN_WAS, PORCH)
    how_long = await _rows(rig, QueryKind.HOW_LONG_ON, PORCH)

    named = {"entity_id": "light.hallway_porch", "name": "Hallway Porch", "state": "on"}
    at = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert when == [named | {"at": at, "spoken": {"at": "today at nine o'clock in the morning"}}]
    assert how_long == [named | {"seconds": 5400, "spoken": {"seconds": "an hour and a half"}}]


async def test_a_state_never_entered_has_no_moment_to_say() -> None:
    rig = build_read_rig(spoken=SPOKEN)

    when = await _rows(rig, QueryKind.WHEN_WAS, PORCH, state="on")

    assert when == [
        {"entity_id": "light.hallway_porch", "name": "Hallway Porch", "state": "on", "at": None}
    ]


async def test_the_lowest_highest_and_mean_are_each_said_in_the_recorders_unit() -> None:
    numbers = NumericSummary(Elm.kitchen_temperature, 18.2, 22.7, 20.4, unit="°C")
    rig = build_read_rig(CannedRecorder(statistics=(numbers,)), spoken=SPOKEN)

    rows = await _rows(rig, QueryKind.MIN_MAX_AVG, Elm.kitchen_temperature, PORCH)

    assert rows == [
        {
            "entity_id": "sensor.kitchen_temperature",
            "name": "Kitchen Temperature",
            "min": 18.2,
            "max": 22.7,
            "mean": 20.4,
            "unit": "°C",
            "spoken": {
                "min": "eighteen degrees",
                "max": "twenty-two and a half degrees",
                "mean": "twenty and a half degrees",
            },
        },
        # no numbers, and no unit: nothing to say, and nothing added
        {"entity_id": "light.hallway_porch", "name": "Hallway Porch", "min": None, "max": None,
         "mean": None},
    ]  # fmt: skip

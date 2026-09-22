"""`query` from the recorder: when_was and how_long_on read history, min_max_avg statistics.

What each answer MEANS is pinned here: when an entity last ENTERED a state, how many seconds of
the period it spent in one (a state CARRIED INTO the period included), and what is said about an
entity the recorder holds no numbers or no rows for. At the end, what real houses ask: a whole
room at once, and a lamp whose radio dropped out. Windows, caps and failures are in
`test_query_recorder_limits.py`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from haso_house.domain import (
    EntityId,
    EntryPoint,
    FetchHistory,
    FetchStatistics,
    JsonValue,
    NumericSummary,
    QueryKind,
    ReadQuery,
    StateSample,
    TargetSelector,
    ToolEnvelope,
)
from haso_house.testing import ELM_EPOCH, Elm
from tests.usecases_reads_node.rig import CannedRecorder, ReadRig, as_kitchen, build_read_rig

QUERY = as_kitchen(EntryPoint.QUERY)
PORCH = EntityId("light.hallway_porch")
LOUNGE_CEILING = EntityId("light.lounge_ceiling")
LOUNGE_SHELF = EntityId("light.lounge_shelf")
HOUR = 3600.0
NAMED = {"entity_id": "light.hallway_porch", "name": "Hallway Porch"}


def _about(
    kind: QueryKind, *entity_ids: EntityId, state: str | None = None, hours: int = 24
) -> ReadQuery:
    return ReadQuery(kind, TargetSelector(entity_ids=entity_ids), state=state, period_hours=hours)


async def _ask(rig: ReadRig, query: ReadQuery) -> ToolEnvelope:
    return await rig.service.query(QUERY, query)


async def _porch_on_for_an_hour(rig: ReadRig) -> None:
    """Off at the epoch, on one hour later, off again an hour after that; now is epoch + 3 h."""
    await rig.clock.advance(HOUR)
    rig.house.set_state(PORCH, "on")
    await rig.clock.advance(HOUR)
    rig.house.set_state(PORCH, "off")
    await rig.clock.advance(HOUR)
    rig.sync()


async def test_when_was_says_when_the_entity_last_entered_the_state() -> None:
    rig = build_read_rig()
    await _porch_on_for_an_hour(rig)

    envelope = await _ask(rig, _about(QueryKind.WHEN_WAS, PORCH, state="on"))

    switched_on = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert envelope.to_wire() == {
        "contract": 1,
        "status": "ok",
        "detail": {"kind": "when_was", "rows": [NAMED | {"state": "on", "at": switched_on}]},
    }
    assert [type(request) for request in rig.link.asked] == [FetchHistory]


async def test_when_was_is_null_when_the_entity_was_never_in_that_state() -> None:
    rig = build_read_rig()
    await _porch_on_for_an_hour(rig)

    envelope = await _ask(rig, _about(QueryKind.WHEN_WAS, PORCH, state="on", hours=1))

    assert envelope.detail == {"kind": "when_was", "rows": [NAMED | {"state": "on", "at": None}]}


async def test_when_was_ignores_a_repeated_row_of_the_same_state() -> None:
    start = ELM_EPOCH - timedelta(hours=24)
    rows = (
        StateSample(PORCH, "on", start + timedelta(hours=1)),
        StateSample(PORCH, "on", start + timedelta(hours=2)),  # an attribute changed, no more
        StateSample(PORCH, "off", start + timedelta(hours=3)),
    )
    rig = build_read_rig(CannedRecorder(history=rows))

    envelope = await _ask(rig, _about(QueryKind.WHEN_WAS, PORCH))

    entered = (start + timedelta(hours=1)).isoformat()
    assert envelope.detail == {"kind": "when_was", "rows": [NAMED | {"state": "on", "at": entered}]}


async def test_how_long_on_adds_up_the_time_spent_in_the_state_and_defaults_to_on() -> None:
    rig = build_read_rig()
    await _porch_on_for_an_hour(rig)

    envelope = await _ask(rig, _about(QueryKind.HOW_LONG_ON, PORCH))

    assert envelope.detail == {
        "kind": "how_long_on",
        "rows": [NAMED | {"state": "on", "seconds": 3600}],
    }
    assert [type(request) for request in rig.link.asked] == [FetchHistory]


async def test_how_long_counts_the_last_row_until_now_and_any_state_asked_for() -> None:
    rig = build_read_rig()
    await _porch_on_for_an_hour(rig)

    envelope = await _ask(rig, _about(QueryKind.HOW_LONG_ON, PORCH, state="off"))

    assert envelope.detail is not None
    assert envelope.detail["rows"] == [NAMED | {"state": "off", "seconds": 7200}], (
        "off for the first hour, and from the second switch until now"
    )


async def test_a_row_from_before_the_period_counts_only_from_the_start_of_the_period() -> None:
    start = ELM_EPOCH - timedelta(hours=1)
    rows = (
        StateSample(PORCH, "on", start - timedelta(hours=6)),  # over before the period began
        StateSample(PORCH, "off", start - timedelta(hours=5, minutes=30)),
        StateSample(PORCH, "on", start - timedelta(hours=5)),
        StateSample(PORCH, "off", start + timedelta(minutes=30, milliseconds=600)),
    )
    rig = build_read_rig(CannedRecorder(history=rows))

    envelope = await _ask(rig, _about(QueryKind.HOW_LONG_ON, PORCH, hours=1))

    assert envelope.detail is not None
    assert envelope.detail["rows"] == [NAMED | {"state": "on", "seconds": 1801}], (
        "the first half hour of the period and no more, as whole seconds, rounded"
    )


async def test_min_max_avg_reads_statistics_and_only_statistics() -> None:
    rig = build_read_rig()
    await rig.clock.advance(HOUR)
    rig.house.set_state(Elm.kitchen_temperature, "19.0")
    await rig.clock.advance(HOUR)
    rig.house.set_state(Elm.kitchen_temperature, "23.5", unit_of_measurement="°C")
    rig.sync()

    envelope = await _ask(rig, _about(QueryKind.MIN_MAX_AVG, Elm.kitchen_temperature))

    assert envelope.to_wire() == {
        "contract": 1,
        "status": "ok",
        "detail": {
            "kind": "min_max_avg",
            "rows": [
                {
                    "entity_id": "sensor.kitchen_temperature",
                    "name": "Kitchen Temperature",
                    "min": 19.0,
                    "max": 23.5,
                    "mean": 21.0,
                    "unit": "°C",
                }
            ],
        },
    }
    assert [type(request) for request in rig.link.asked] == [FetchStatistics]


async def test_statistics_carry_the_recorders_own_unit_whatever_the_mirror_shows() -> None:
    # Long-term statistics are kept in their own unit. These figures are Fahrenheit: beside the
    # unit the mirror DISPLAYS they would be spoken as 68 degrees Celsius in the kitchen.
    numbers = NumericSummary(Elm.kitchen_temperature, 64.4, 71.6, 68.0, unit="°F")
    rig = build_read_rig(CannedRecorder(statistics=(numbers,)))
    rig.house.set_state(Elm.kitchen_temperature, "20.0", unit_of_measurement="°C")
    rig.sync()

    envelope = await _ask(rig, _about(QueryKind.MIN_MAX_AVG, Elm.kitchen_temperature, PORCH))

    assert envelope.detail is not None
    assert envelope.detail["rows"] == [
        {
            "entity_id": "sensor.kitchen_temperature",
            "name": "Kitchen Temperature",
            "min": 64.4,
            "max": 71.6,
            "mean": 68.0,
            "unit": "°F",
        },
        NAMED | {"min": None, "max": None, "mean": None},  # the recorder holds no numbers for it
    ]


async def _rows(rig: ReadRig, kind: QueryKind, state: str = "on", hours: int = 1) -> JsonValue:
    query = ReadQuery(kind, TargetSelector(entity_ids=(PORCH,)), state=state, period_hours=hours)
    envelope = await rig.service.query(QUERY, query)
    assert envelope.detail is not None
    return envelope.detail["rows"]


async def _switch(rig: ReadRig, state: str, after_s: float) -> None:
    await rig.clock.advance(after_s)
    rig.house.set_state(PORCH, state)


async def test_a_state_carried_into_the_period_is_not_the_moment_it_was_entered() -> None:
    rig = build_read_rig()
    await _switch(rig, "on", HOUR)  # 09:00, and still on at 13:00
    await rig.clock.advance(4 * HOUR)
    rig.sync()

    when = await _rows(rig, QueryKind.WHEN_WAS)
    how_long = await _rows(rig, QueryKind.HOW_LONG_ON)
    how_long_off = await _rows(rig, QueryKind.HOW_LONG_ON, state="off")

    switched_on = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert when == [NAMED | {"state": "on", "at": switched_on}], (
        "the start of the period was reported as the moment the light came on"
    )
    assert how_long == [NAMED | {"state": "on", "seconds": 3600}], "on for the whole period"
    assert how_long_off == [NAMED | {"state": "off", "seconds": 0}]


async def test_a_state_left_during_the_period_was_not_entered_in_it() -> None:
    rig = build_read_rig()
    await _switch(rig, "on", HOUR)
    await _switch(rig, "off", 3.5 * HOUR)  # on at 09:00, off at 12:30; asked at 13:00
    await rig.clock.advance(0.5 * HOUR)
    rig.sync()

    when_on = await _rows(rig, QueryKind.WHEN_WAS)
    when_off = await _rows(rig, QueryKind.WHEN_WAS, state="off")
    how_long = await _rows(rig, QueryKind.HOW_LONG_ON)

    switched_off = (ELM_EPOCH + timedelta(hours=4.5)).isoformat()
    assert when_on == [NAMED | {"state": "on", "at": None}], "an entry time was made up"
    assert when_off == [NAMED | {"state": "off", "at": switched_off}]
    assert how_long == [NAMED | {"state": "on", "seconds": 1800}], "counted from the start"


async def test_an_entry_after_a_carried_state_is_found_and_both_stretches_are_counted() -> None:
    rig = build_read_rig()
    await _switch(rig, "on", HOUR)
    await _switch(rig, "off", 3.25 * HOUR)  # carried in as on; off at 12:15
    await _switch(rig, "on", 0.5 * HOUR)  # on again at 12:45
    await rig.clock.advance(0.25 * HOUR)
    rig.sync()

    when = await _rows(rig, QueryKind.WHEN_WAS)
    how_long = await _rows(rig, QueryKind.HOW_LONG_ON)

    back_on = (ELM_EPOCH + timedelta(hours=4.75)).isoformat()
    assert when == [NAMED | {"state": "on", "at": back_on}]
    assert how_long == [NAMED | {"state": "on", "seconds": 1800}], "12:00-12:15 and 12:45-13:00"


async def test_a_mirror_that_runs_ahead_of_the_clock_never_makes_a_negative_time() -> None:
    rig = build_read_rig(CannedRecorder())
    rig.house.set_state(PORCH, "on")
    rig.sync()
    await rig.clock.advance(HOUR)
    snapshot = rig.view.snapshot()
    held = snapshot.state(PORCH)
    assert held is not None
    ahead = replace(held, last_changed=rig.clock.now() + timedelta(seconds=30))
    rig.view.replace(snapshot.with_state(ahead))

    how_long = await _rows(rig, QueryKind.HOW_LONG_ON)

    assert how_long == [NAMED | {"state": "on", "seconds": 0}]


def _per_entity(envelope: ToolEnvelope, key: str) -> dict[str, JsonValue]:
    assert envelope.detail is not None
    rows = envelope.detail["rows"]
    assert isinstance(rows, list)
    return {str(row["entity_id"]): row[key] for row in rows if isinstance(row, dict)}


async def test_a_room_is_answered_light_by_light_each_from_its_own_rows() -> None:
    # "How long have the lounge lights been on?" ONE recorder reply holds the rows of all three,
    # interleaved by time: a row of the lamp must never count for the ceiling or the shelf.
    rig = build_read_rig()
    await rig.clock.advance(0.5 * HOUR)
    rig.house.set_state(LOUNGE_CEILING, "on")  # 08:30 to 08:45
    await rig.clock.advance(0.25 * HOUR)
    rig.house.set_state(LOUNGE_CEILING, "off")
    await rig.clock.advance(0.25 * HOUR)
    rig.house.set_state(Elm.lounge_lamp, "on")  # 09:00 to 10:00; the shelf stays off all day
    await rig.clock.advance(HOUR)
    rig.house.set_state(Elm.lounge_lamp, "off")
    await rig.clock.advance(HOUR)
    rig.sync()
    lounge_lights = TargetSelector(area="lounge", domain="light")

    how_long = await _ask(rig, ReadQuery(QueryKind.HOW_LONG_ON, lounge_lights))
    when = await _ask(rig, ReadQuery(QueryKind.WHEN_WAS, lounge_lights))

    assert _per_entity(how_long, "seconds") == {
        LOUNGE_CEILING: 900,
        Elm.lounge_lamp: 3600,
        LOUNGE_SHELF: 0,
    }
    assert _per_entity(when, "at") == {
        LOUNGE_CEILING: (ELM_EPOCH + timedelta(minutes=30)).isoformat(),
        Elm.lounge_lamp: (ELM_EPOCH + timedelta(hours=1)).isoformat(),
        LOUNGE_SHELF: None,
    }
    assert len(rig.link.asked) == 2, "one recorder read per question, not one per light"


async def test_an_entity_the_recorder_keeps_no_rows_for_is_answered_from_the_mirror() -> None:
    # Excluding an entity from the recorder is ordinary housekeeping. The mirror still knows that
    # the light is on and since when: "on for 0 seconds" would be said of a light that is lit.
    rig = build_read_rig(CannedRecorder())
    await _switch(rig, "on", HOUR)
    await rig.clock.advance(2 * HOUR)
    rig.sync()

    last_hour = await _rows(rig, QueryKind.HOW_LONG_ON, hours=1)
    today = await _rows(rig, QueryKind.HOW_LONG_ON, hours=24)
    off_today = await _rows(rig, QueryKind.HOW_LONG_ON, state="off", hours=24)
    when = await _rows(rig, QueryKind.WHEN_WAS, hours=24)

    switched_on = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert last_hour == [NAMED | {"state": "on", "seconds": 3600}], "the whole of the last hour"
    assert today == [NAMED | {"state": "on", "seconds": 7200}], "since the mirror saw it come on"
    assert off_today == [NAMED | {"state": "off", "seconds": 0}]
    assert when == [NAMED | {"state": "on", "at": switched_on}]


async def test_a_light_back_from_a_radio_dropout_did_not_come_on_at_that_moment() -> None:
    # Real history is full of `unavailable` rows: a Zigbee lamp that drops off for a minute.
    rig = build_read_rig()
    await _switch(rig, "on", HOUR)  # switched on at 09:00
    await _switch(rig, "unavailable", 0.5 * HOUR)
    await _switch(rig, "on", 60)  # back at 09:31, still lit
    await rig.clock.advance(HOUR)
    rig.sync()

    when = await _rows(rig, QueryKind.WHEN_WAS, hours=24)

    switched_on = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert when == [NAMED | {"state": "on", "at": switched_on}], (
        "asked when the porch light came on, a person is told when its radio came back"
    )

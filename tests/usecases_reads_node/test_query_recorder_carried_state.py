"""`when_was` and `how_long_on` against a reply shaped like the real recorder facade's.

The facade asks Home Assistant for the state each entity was in when the period BEGAN, and that
row is stamped with the period's start, whenever the state really began. It is evidence of a
state, never of a change: `how_long_on` counts it from the start of the period, and `when_was`
must not mistake it for the moment the entity entered the state. Both are tested against one
and the same reply.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from haso_house.domain.actions import TargetSelector
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.readings import QueryKind, ReadQuery, StateSample
from haso_house.testing.fake_clock import ELM_EPOCH
from tests.usecases_reads_node.recorders import CannedRecorder, CarriedStateRecorder
from tests.usecases_reads_node.rig import ReadRig, as_kitchen, build_read_rig

QUERY = as_kitchen(EntryPoint.QUERY)
PORCH = EntityId("light.hallway_porch")
HOUR = 3600.0
NAMED = {"entity_id": "light.hallway_porch", "name": "Hallway Porch"}


async def _rows(rig: ReadRig, kind: QueryKind, state: str = "on", hours: int = 1) -> JsonValue:
    query = ReadQuery(kind, TargetSelector(entity_ids=(PORCH,)), state=state, period_hours=hours)
    envelope = await rig.service.query(QUERY, query)
    assert envelope.detail is not None
    return envelope.detail["rows"]


async def _switch(rig: ReadRig, state: str, after_s: float) -> None:
    await rig.clock.advance(after_s)
    rig.house.set_state(PORCH, state)


async def test_the_double_answers_like_the_facade_with_the_carried_state_first() -> None:
    rig = build_read_rig(carried_state=True)
    await _switch(rig, "on", HOUR)
    await rig.clock.advance(4 * HOUR)
    rig.sync()

    await _rows(rig, QueryKind.WHEN_WAS)

    assert isinstance(rig.recorder, CarriedStateRecorder)
    (window,) = rig.recorder.windows
    assert await rig.recorder.history(window) == (StateSample(PORCH, "on", window.start),)


async def test_a_state_carried_into_the_period_is_not_the_moment_it_was_entered() -> None:
    rig = build_read_rig(carried_state=True)
    await _switch(rig, "on", HOUR)  # 09:00, and still on at 13:00
    await rig.clock.advance(4 * HOUR)
    rig.sync()

    when = await _rows(rig, QueryKind.WHEN_WAS)
    how_long = await _rows(rig, QueryKind.HOW_LONG_ON)

    switched_on = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert when == [NAMED | {"state": "on", "at": switched_on}], (
        "the start of the period was reported as the moment the light came on"
    )
    assert how_long == [NAMED | {"state": "on", "seconds": 3600}], "on for the whole period"


async def test_a_state_left_during_the_period_was_not_entered_in_it() -> None:
    rig = build_read_rig(carried_state=True)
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
    rig = build_read_rig(carried_state=True)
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


async def test_a_change_inside_the_period_reads_the_same_in_either_reply_shape() -> None:
    answers: list[JsonValue] = []
    for carried_state in (False, True):
        rig = build_read_rig(carried_state=carried_state)
        await _switch(rig, "on", HOUR)
        await _switch(rig, "off", HOUR)
        await rig.clock.advance(HOUR)
        rig.sync()
        answers.append(await _rows(rig, QueryKind.WHEN_WAS, hours=24))
        answers.append(await _rows(rig, QueryKind.HOW_LONG_ON, state="off", hours=24))

    switched_on = (ELM_EPOCH + timedelta(hours=1)).isoformat()
    assert answers[:2] == answers[2:]
    assert answers[0] == [NAMED | {"state": "on", "at": switched_on}]
    assert answers[1] == [NAMED | {"state": "off", "seconds": 7200}]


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

"""History, statistics, logbook and system log: the frames asked, and what the replies become."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from haso_house.domain.diagnostics import SystemLogLevel
from haso_house.domain.ha_requests import (
    FetchHistory,
    FetchLogbook,
    FetchStatistics,
    FetchSystemLog,
)
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import RecorderWindow
from haso_house.ha.commands.errors import HaDecodeError
from haso_house.ha.commands.replies import decode
from haso_house.ha.commands.requests import encode

START = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
LAMP = EntityId("light.lounge_lamp")
THERMOMETER = EntityId("sensor.kitchen_temperature")


def window(*entity_ids: EntityId, hours: float = 1, max_rows: int = 500) -> RecorderWindow:
    return RecorderWindow(entity_ids or (LAMP,), START, START + timedelta(hours=hours), max_rows)


def at(minutes: float) -> float:
    return (START + timedelta(minutes=minutes)).timestamp()


def test_history_is_asked_for_the_window_and_its_entities_without_attributes() -> None:
    (frame,) = encode(FetchHistory(window(LAMP, THERMOMETER)))

    assert frame == {
        "type": "history/history_during_period",
        "start_time": "2026-03-02T08:00:00+00:00",
        "end_time": "2026-03-02T09:00:00+00:00",
        "entity_ids": [LAMP, THERMOMETER],
        "include_start_time_state": True,
        "significant_changes_only": True,
        "minimal_response": True,
        "no_attributes": True,
    }


def test_history_rows_become_samples_at_the_time_the_state_changed() -> None:
    reply: Any = {LAMP: [{"s": "off", "lu": at(0)}, {"s": "on", "lu": at(20), "lc": at(10)}]}

    samples = decode(FetchHistory(window()), [reply])

    assert [(sample.state, sample.at) for sample in samples] == [
        ("off", START),
        ("on", START + timedelta(minutes=10)),
    ]


def test_a_row_that_repeats_the_state_is_an_attribute_update_and_not_a_change() -> None:
    reply: Any = {
        LAMP: [
            {"s": "on", "lu": at(0)},
            {"s": "on", "lu": at(5), "lc": at(0)},
            {"s": "off", "lu": at(9)},
        ]
    }

    samples = decode(FetchHistory(window()), [reply])

    assert [sample.state for sample in samples] == ["on", "off"]


def test_history_honours_max_rows_with_the_newest_rows_oldest_first() -> None:
    states = ["off", "on"] * 3
    reply: Any = {
        LAMP: [{"s": state, "lu": at(minute)} for minute, state in enumerate(states)],
        THERMOMETER: [{"s": "20.5", "lu": at(2.5)}, {"s": "21.0", "lu": at(4.5)}],
    }

    samples = decode(FetchHistory(window(LAMP, THERMOMETER, max_rows=3)), [reply])

    assert [(sample.entity_id, sample.state) for sample in samples] == [
        (LAMP, "off"),
        (THERMOMETER, "21.0"),
        (LAMP, "on"),
    ]
    assert [sample.at for sample in samples] == sorted(sample.at for sample in samples)


def test_a_history_reply_only_yields_the_entities_that_were_asked_for() -> None:
    # Operators may not read the history of people; a reply must not be a way to get it anyway.
    reply: Any = {LAMP: [{"s": "on", "lu": at(1)}], "person.resident": [{"s": "home", "lu": at(2)}]}

    samples = decode(FetchHistory(window(LAMP)), [reply])

    assert {sample.entity_id for sample in samples} == {LAMP}


def test_an_entity_without_history_is_simply_absent() -> None:
    assert decode(FetchHistory(window(LAMP, THERMOMETER)), [{}]) == ()


@pytest.mark.parametrize(
    "reply",
    [
        "not an object",
        {LAMP: "not a list"},
        {LAMP: ["not a row"]},
        {LAMP: [{"lu": 1.0}]},
        {LAMP: [{"s": "on"}]},
        {LAMP: [{"s": "on", "lu": 1e30}]},
    ],
)
def test_a_history_row_of_the_wrong_shape_is_loud_not_an_empty_answer(reply: Any) -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchHistory(window()), [reply])


def test_short_windows_ask_for_five_minute_statistics_and_long_ones_for_hourly() -> None:
    (day,) = encode(FetchStatistics(window(THERMOMETER, hours=24)))
    (week,) = encode(FetchStatistics(window(THERMOMETER, hours=168)))

    assert day == {
        "type": "recorder/statistics_during_period",
        "start_time": "2026-03-02T08:00:00+00:00",
        "end_time": "2026-03-03T08:00:00+00:00",
        "statistic_ids": [THERMOMETER],
        "period": "5minute",
        "types": ["min", "max", "mean"],
    }
    assert week["period"] == "hour"


def test_statistics_rows_are_folded_into_one_summary_per_entity() -> None:
    reply = {
        THERMOMETER: [
            {"start": 0, "end": 1, "min": 19.0, "max": 21.0, "mean": 20.0},
            {"start": 1, "end": 2, "min": 18.5, "max": 22.5, "mean": 21.0},
            {"start": 2, "end": 3, "min": None, "max": None, "mean": None},
        ],
        "sensor.somebody_elses": [{"min": 1, "max": 2, "mean": 1.5}],
    }

    (summary,) = decode(FetchStatistics(window(THERMOMETER, LAMP)), [reply])

    assert summary.entity_id == THERMOMETER
    assert (summary.minimum, summary.maximum, summary.mean) == (18.5, 22.5, 20.5)
    assert summary.unit is None


def test_a_statistics_reply_of_the_wrong_shape_is_refused() -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchStatistics(window(THERMOMETER)), [[1, 2, 3]])


def test_the_logbook_is_asked_for_the_window_and_its_entities() -> None:
    (frame,) = encode(FetchLogbook(window(LAMP)))

    assert frame == {
        "type": "logbook/get_events",
        "start_time": "2026-03-02T08:00:00+00:00",
        "end_time": "2026-03-02T09:00:00+00:00",
        "entity_ids": [LAMP],
    }


def test_logbook_rows_become_entries_and_a_bare_state_gets_a_message() -> None:
    reply = [
        {"when": at(1), "name": "Lounge Lamp", "state": "on", "entity_id": LAMP},
        {
            "when": at(2),
            "name": "Lounge Lamp",
            "message": "was switched by a wall button",
            "entity_id": LAMP,
        },
        {"when": at(3), "name": "Elm Cottage", "message": "started"},
        {"when": at(4), "entity_id": LAMP},
    ]

    entries = decode(FetchLogbook(window(LAMP)), [reply])

    assert [(entry.name, entry.message, entry.entity_id) for entry in entries] == [
        ("Lounge Lamp", "changed to on", LAMP),
        ("Lounge Lamp", "was switched by a wall button", LAMP),
        ("Elm Cottage", "started", None),
        (LAMP, "", LAMP),
    ]
    assert entries[0].at == START + timedelta(minutes=1)


def test_the_logbook_honours_max_rows_and_leaves_other_entities_out() -> None:
    reply = [
        {"when": at(minute), "name": "Lounge Lamp", "state": "on", "entity_id": LAMP}
        for minute in (5, 1, 4, 2, 3)
    ]
    reply.append(
        {"when": at(6), "name": "A resident", "state": "home", "entity_id": "person.resident"}
    )

    entries = decode(FetchLogbook(window(LAMP, max_rows=2)), [reply])

    assert [entry.at for entry in entries] == [
        START + timedelta(minutes=4),
        START + timedelta(minutes=5),
    ]


@pytest.mark.parametrize("reply", ["not a list", ["not a row"], [{"name": "no time"}]])
def test_a_logbook_reply_of_the_wrong_shape_is_refused(reply: Any) -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchLogbook(window()), [reply])


def test_the_system_log_is_one_frame_and_comes_back_newest_first() -> None:
    reply = [
        {
            "name": "homeassistant.components.hue",
            "message": ["Bridge unreachable", "Retrying"],
            "level": "ERROR",
            "timestamp": at(1),
            "count": 3,
            "source": ["hue/bridge.py", 12],
        },
        {
            "name": "homeassistant.core",
            "message": "Something slow",
            "level": "WARNING",
            "timestamp": at(9),
        },
    ]

    assert encode(FetchSystemLog()) == ({"type": "system_log/list"},)
    newest, oldest = decode(FetchSystemLog(), [reply])

    assert (newest.source, newest.level, newest.message, newest.count) == (
        "homeassistant.core",
        SystemLogLevel.WARNING,
        "Something slow",
        1,
    )
    assert (oldest.level, oldest.message, oldest.count) == (
        SystemLogLevel.ERROR,
        "Bridge unreachable\nRetrying",
        3,
    )


@pytest.mark.parametrize(
    "reply",
    [
        "not a list",
        [{"level": "LOUD", "timestamp": 1.0}],
        [{"level": "ERROR"}],
        [{"timestamp": 1.0}],
    ],
)
def test_a_system_log_of_the_wrong_shape_is_refused(reply: Any) -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchSystemLog(), [reply])

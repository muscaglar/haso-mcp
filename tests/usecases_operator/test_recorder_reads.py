"""`history`, `logbook` and `system_log`: bounded, redacted, marked, and honest when down."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from haso_house.domain import (
    PRIVATE_LABEL,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    FetchHistory,
    FetchLogbook,
    FetchSystemLog,
    HistoryRequest,
    LogbookEntry,
    ReasonCode,
    RecorderWindow,
    StateSample,
    SystemLogEntry,
    SystemLogLevel,
    TailRequest,
    ToolEnvelope,
)
from haso_house.ports import HaRequestFailedError
from haso_house.testing import ELM_EPOCH, FakeClock, make_entity, make_state
from haso_house.usecases import OperatorService
from tests.usecases_operator.rig import (
    ALARM,
    HEX_TOKEN,
    JWT,
    PERSON,
    PHONE,
    PORCH,
    SAFE_URL,
    TOKENISED_URL,
    TRACKER,
    ZONE,
    Bench,
    bench,
    detail_of,
    finished,
    rows_of,
    wire_text,
)

HISTORY = EntryPoint.HISTORY
LOGBOOK = EntryPoint.LOGBOOK
SYSTEM_LOG = EntryPoint.SYSTEM_LOG
NOTE = EntityId("sensor.kitchen_temperature")
WHEREABOUTS = EntityId("sensor.ana_phone_area")
SAID = EntityId("sensor.last_heard")


def unavailable(answer: ToolEnvelope) -> ReasonCode | None:
    assert answer.status is EnvelopeStatus.UNAVAILABLE
    return answer.reason


async def test_history_returns_state_changes_oldest_first() -> None:
    rig = bench()
    await rig.clock.advance(60)
    rig.house.set_state(PORCH, "on")

    answer = await rig.operator.history(rig.ctx(HISTORY), HistoryRequest((PORCH,)))

    assert detail_of(answer) == {
        "rows": [
            {"entity_id": PORCH, "state": "off", "at": "2026-03-02T08:00:00+00:00"},
            {"entity_id": PORCH, "state": "on", "at": "2026-03-02T08:01:00+00:00"},
        ],
        "truncated": False,
        "untrusted": True,
    }


@pytest.mark.parametrize("tool", ["history", "logbook"])
async def test_the_recorder_is_asked_for_the_period_and_at_most_2000_rows(tool: str) -> None:
    rig = bench()
    eight = tuple(rig.view.snapshot().entities)[:8]
    request = HistoryRequest(eight, period_hours=168)

    await getattr(rig.operator, tool)(rig.ctx(EntryPoint(tool)), request)

    (asked,) = rig.link.asked
    assert isinstance(asked, FetchHistory | FetchLogbook)
    assert asked.window == RecorderWindow(
        eight, ELM_EPOCH - timedelta(hours=168), ELM_EPOCH, max_rows=2000
    )


@pytest.mark.parametrize("tool", ["history", "logbook"])
async def test_a_reply_that_fills_the_cap_is_reported_as_truncated(tool: str) -> None:
    rig = bench()
    for second in range(2000):
        at = ELM_EPOCH - timedelta(seconds=second + 1)
        rig.house.recorder.remember(make_state(PORCH, "on" if second % 2 else "off", at))

    answer = await getattr(rig.operator, tool)(rig.ctx(EntryPoint(tool)), HistoryRequest((PORCH,)))

    assert len(rows_of(answer)) == 2000
    assert detail_of(answer)["truncated"] is True


@pytest.mark.parametrize("tool", ["history", "logbook"])
@pytest.mark.parametrize("entity_id", [ALARM, PHONE, WHEREABOUTS, SAID])
async def test_the_past_of_whatever_records_where_somebody_is_is_refused_by_the_use_case(
    tool: str, entity_id: EntityId
) -> None:
    # Whatever the request type let through: a week of `armed_away`, or of a phone's street
    # address (a `sensor` of the Companion app), is a week of who was home. So is the room a phone
    # was in. And a sensor the owner labelled holds what somebody said.
    rig = bench()
    rig.add_phone()
    rig.house.add_entity(make_entity(WHEREABOUTS, platform="bermuda"), "Bedroom")
    rig.house.add_entity(make_entity(SAID, platform="mqtt", labels=(PRIVATE_LABEL,)), "turn it on")
    rig.resync()
    forged = HistoryRequest((PORCH,), period_hours=168)
    object.__setattr__(forged, "entity_ids", (PORCH, entity_id))

    answer = await getattr(rig.operator, tool)(rig.ctx(EntryPoint(tool)), forged)

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.INVALID_ARGUMENTS)
    assert rig.link.asked == []


@pytest.mark.parametrize("tool", ["history", "logbook"])
async def test_the_past_of_an_entity_the_mirror_does_not_know_is_a_miss(tool: str) -> None:
    # A phone that was removed has no platform left to judge it by; the recorder still has its past.
    rig = bench()
    gone = HistoryRequest((PORCH, PHONE))

    answer = await getattr(rig.operator, tool)(rig.ctx(EntryPoint(tool)), gone)

    assert (answer.status, answer.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert rig.link.asked == []


class ChattyReader:
    """A `DiagnosticsReader` that answers more than it was asked: somebody's whereabouts."""

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        del window
        return (
            StateSample(PORCH, "on", ELM_EPOCH),
            StateSample(PERSON, "not_home", ELM_EPOCH),
            StateSample(TRACKER, "home", ELM_EPOCH),
            StateSample(ZONE, "2", ELM_EPOCH),
            StateSample(PHONE, "1 Elm Lane", ELM_EPOCH),
        )

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        del window
        return (
            LogbookEntry(ELM_EPOCH, "Porch", "turned on", PORCH),
            LogbookEntry(ELM_EPOCH, "Resident", "left the house", PERSON),
            LogbookEntry(ELM_EPOCH, "Home", "changed to 2", ZONE),
            LogbookEntry(ELM_EPOCH, "Home Assistant", "started"),
        )

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        return ()


async def test_rows_about_people_are_dropped_even_when_the_reader_returns_them() -> None:
    rig = bench()
    operator = _operator_over(rig, ChattyReader())

    history = await operator.history(rig.ctx(HISTORY), HistoryRequest((PORCH,)))
    logbook = await operator.logbook(rig.ctx(LOGBOOK), HistoryRequest((PORCH,)))

    assert [row["entity_id"] for row in rows_of(history)] == [PORCH]
    assert [row["name"] for row in rows_of(logbook)] == ["Porch", "Home Assistant"]
    assert "entity_id" not in rows_of(logbook)[1]
    for answer in (history, logbook):
        assert "home" not in wire_text(answer).replace("Home Assistant", "")
        assert "Elm Lane" not in wire_text(answer)


async def test_logbook_lines_are_masked_and_marked_as_untrusted() -> None:
    rig = bench()
    rig.house.set_state(NOTE, TOKENISED_URL)

    answer = await rig.operator.logbook(rig.ctx(LOGBOOK), HistoryRequest((NOTE,)))

    detail = detail_of(answer)
    assert detail["untrusted"] is True
    assert detail["truncated"] is False
    assert rows_of(answer)[-1] == {
        "at": "2026-03-02T08:00:00+00:00",
        "name": "Kitchen Temperature",
        "message": f"changed to {SAFE_URL}",
        "entity_id": NOTE,
    }
    assert HEX_TOKEN not in wire_text(answer)


class TriggeredReader(ChattyReader):
    """The logbook of an automation, as Home Assistant writes down what set it off."""

    def __init__(self, why: str) -> None:
        self._why = why

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        (asked,) = window.entity_ids
        return (LogbookEntry(ELM_EPOCH, "Everything off", self._why, asked),)


@pytest.mark.parametrize(
    ("why", "told"),
    [
        ("triggered by numeric state of zone.home", "triggered"),
        ("triggered by person.resident leaving Home", "triggered"),
        ("triggered by state of sensor.phone_geocoded_location", "triggered"),
        ("triggered by state of sensor.last_heard", "triggered"),
        ("triggered by state of sensor.a_phone_long_gone", "triggered"),
        ("triggered by state of light.hallway_porch", "triggered by state of light.hallway_porch"),
        ("triggered by time pattern", "triggered by time pattern"),
        ("reads example.com every hour", "reads example.com every hour"),
    ],
)
async def test_a_logbook_line_does_not_say_that_people_left_by_what_set_an_automation_off(
    why: str, told: str
) -> None:
    rig = bench()
    rig.add_phone()
    rig.house.add_entity(make_entity(SAID, platform="mqtt", labels=(PRIVATE_LABEL,)), "turn it on")
    rig.resync()
    operator = _operator_over(rig, TriggeredReader(why))
    asked = HistoryRequest((EntityId("automation.morning_lights"),))

    answer = await operator.logbook(rig.ctx(LOGBOOK), asked)

    assert [row["message"] for row in rows_of(answer)] == [told]


async def test_the_name_a_logbook_line_is_filed_under_is_masked_too() -> None:
    rig = bench()
    rig.house.recorder.remember(make_state(PORCH, "on"), name=f"Porch {HEX_TOKEN}")

    answer = await rig.operator.logbook(rig.ctx(LOGBOOK), HistoryRequest((PORCH,)))

    assert rows_of(answer)[-1]["name"] == "Porch [redacted]"
    assert HEX_TOKEN not in wire_text(answer)


async def test_a_state_in_the_history_is_masked_and_the_history_is_marked_as_untrusted() -> None:
    rig = bench()
    rig.house.set_state(NOTE, JWT)

    answer = await rig.operator.history(rig.ctx(HISTORY), HistoryRequest((NOTE,)))

    assert [row["state"] for row in rows_of(answer)] == ["20.5", "[redacted]"]
    assert detail_of(answer)["untrusted"] is True


async def test_the_system_log_is_newest_first_cut_to_the_limit_masked_and_untrusted() -> None:
    rig = bench()
    log = rig.house.recorder.log_problem
    log(ELM_EPOCH, "components/mqtt/client.py", "old news")
    log(ELM_EPOCH + timedelta(minutes=1), "custom_components/elm_thing", f"login with {JWT} failed")
    log(ELM_EPOCH + timedelta(minutes=2), "core.py", "kettle " * 200, SystemLogLevel.WARNING)

    answer = await rig.operator.system_log(rig.ctx(SYSTEM_LOG), TailRequest(limit=2))

    detail = detail_of(answer)
    newest, second = rows_of(answer)
    assert (detail["untrusted"], detail["truncated"]) == (True, True)
    assert (newest["level"], newest["source"], newest["count"]) == ("warning", "core.py", 1)
    assert isinstance(newest["message"], str)
    assert len(newest["message"]) <= 500
    assert second == {
        "at": "2026-03-02T08:01:00+00:00",
        "level": "error",
        "source": "custom_components/elm_thing",
        "message": "login with [redacted] failed",
        "count": 1,
    }


async def test_where_a_problem_was_logged_from_is_masked_like_its_message() -> None:
    rig = bench()
    rig.house.recorder.log_problem(ELM_EPOCH, f"elm_thing/api.py?token={HEX_TOKEN}", "failed")

    answer = await rig.operator.system_log(rig.ctx(SYSTEM_LOG), TailRequest())

    assert rows_of(answer)[0]["source"] == "elm_thing/api.py?[redacted]"
    assert HEX_TOKEN not in wire_text(answer)


async def test_a_system_log_of_exactly_the_limit_is_whole_and_not_said_to_be_cut() -> None:
    # "truncated" sends whoever reads it back to ask for more: said of a whole log, for nothing.
    rig = bench()
    rig.house.recorder.log_problem(ELM_EPOCH, "core.py", "one problem")
    rig.house.recorder.log_problem(ELM_EPOCH + timedelta(minutes=1), "core.py", "and another")

    answer = await rig.operator.system_log(rig.ctx(SYSTEM_LOG), TailRequest(limit=2))

    assert detail_of(answer)["truncated"] is False
    assert [row["message"] for row in rows_of(answer)] == ["and another", "one problem"]


async def test_a_token_that_may_not_read_the_system_log_is_answered_history_unavailable() -> None:
    rig = bench()
    rig.link.fail_next(FetchSystemLog, HaRequestFailedError("unauthorized"))

    answer = await rig.operator.system_log(rig.ctx(SYSTEM_LOG), TailRequest())

    assert unavailable(answer) is ReasonCode.HISTORY_UNAVAILABLE
    assert "unauthorized" not in wire_text(answer)


async def test_a_house_that_is_not_connected_is_house_unavailable() -> None:
    rig = bench()
    rig.link.disconnect()

    answer = await rig.operator.logbook(rig.ctx(LOGBOOK), HistoryRequest((PORCH,)))

    assert unavailable(answer) is ReasonCode.HOUSE_UNAVAILABLE


class StuckReader:
    """A `DiagnosticsReader` without a time limit of its own: every read sleeps for an hour."""

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self.abandoned = 0

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        del window
        return await self._never()

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        del window
        return await self._never()

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        return await self._never()

    async def _never(self) -> tuple[()]:
        try:
            await self._clock.sleep(3600)
        except asyncio.CancelledError:
            self.abandoned += 1
            raise
        return ()


@pytest.mark.parametrize("tool", ["history", "logbook", "system_log"])
async def test_a_reader_that_never_answers_is_given_up_on_and_cleaned_up(tool: str) -> None:
    rig = bench()
    reader = StuckReader(rig.clock)
    operator = _operator_over(rig, reader)
    request = TailRequest() if tool == "system_log" else HistoryRequest((PORCH,))

    call = asyncio.ensure_future(getattr(operator, tool)(rig.ctx(EntryPoint(tool)), request))
    await rig.clock.advance(19)  # literal seconds: the documented limit is twenty
    assert not call.done()
    await rig.clock.advance(1)

    assert unavailable(await finished(call)) is ReasonCode.HISTORY_UNAVAILABLE
    assert reader.abandoned == 1
    assert rig.clock.sleepers == 0


def _operator_over(rig: Bench, reader: ChattyReader | StuckReader) -> OperatorService:
    return OperatorService(
        rig.guard, rig.view, rig.clients, reader, rig.audit, rig.clock, rig.telemetry
    )

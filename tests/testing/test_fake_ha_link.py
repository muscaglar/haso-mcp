"""Where the fake link must behave as Home Assistant's connection does, or a test on it lies.

Every request type has its answer, replies are cut and reduced as the real decoder cuts them,
a caller's time limit holds, a slow hub has carried the call out before its late reply, and what
happens while the link is down is lost. The knobs themselves (`hold`, `fail_next`, `disconnect`)
are used by the tests of the executor, the facades and the house model, which fail when one breaks.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from haso_house import domain
from haso_house.domain import (
    AddTodoItem,
    AgendaWindow,
    CalendarEvent,
    CallService,
    CompleteTodoItem,
    EntityId,
    FetchHistory,
    FetchLogbook,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    ForecastKind,
    GetCalendarEvents,
    GetTodoItems,
    GetWeatherForecast,
    HaRequest,
    HouseEvent,
    HouseService,
    JsonValue,
    LinkDown,
    LinkUp,
    RecogniseSentence,
    RecognitionSource,
    RecorderWindow,
    ServiceCall,
    TodoItem,
)
from haso_house.ha.commands import decode
from haso_house.ports import HaLink, HaRequestFailedError, HaRequestTimeoutError
from haso_house.testing import Elm, FakeClock, FakeHaLink, elm_cottage

LIGHT_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))
T = 5.0


def _link() -> tuple[FakeHaLink, FakeClock, list[HouseEvent]]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    events: list[HouseEvent] = []
    link.listen(events.append)
    return link, clock, events


def _requests_the_domain_exports() -> set[str]:
    """The name of every concrete Home Assistant request type in the domain's public surface."""
    exported = {name: getattr(domain, name) for name in domain.__all__}
    return {
        name
        for name, kind in exported.items()
        if isinstance(kind, type) and issubclass(kind, HaRequest) and kind is not HaRequest
    }


async def test_every_request_the_domain_exports_is_answered_with_its_typed_reply() -> None:
    link, clock, _ = _link()
    port: HaLink = link
    hour = (clock.now() - timedelta(hours=1), clock.now())
    window = RecorderWindow((Elm.kitchen_temperature,), *hour)
    calendar, supper = EntityId("calendar.family"), CalendarEvent("18:30", "19:30", False, "Supper")
    link.house.calendars[calendar] = [supper]

    await port.ask(CallService(LIGHT_ON), timeout_s=T)
    registries = await port.ask(FetchRegistries(), timeout_s=T)
    states = await port.ask(FetchStates(), timeout_s=T)
    one = await port.ask(FetchState(Elm.front_door), timeout_s=T)
    missing = await port.ask(FetchState(EntityId("light.attic")), timeout_s=T)
    history = await port.ask(FetchHistory(window), timeout_s=T)
    statistics = await port.ask(FetchStatistics(window), timeout_s=T)
    logbook = await port.ask(FetchLogbook(window), timeout_s=T)
    system_log = await port.ask(FetchSystemLog(), timeout_s=T)
    recognition = await port.ask(RecogniseSentence("hello there", "en-GB"), timeout_s=T)
    events = await port.ask(GetCalendarEvents(calendar, AgendaWindow(*hour)), timeout_s=T)
    week = await port.ask(GetWeatherForecast(Elm.weather, ForecastKind.DAILY), timeout_s=T)
    shopping = EntityId("todo.shopping")
    link.house.todo_lists[shopping] = [{"summary": "Bread", "uid": "b", "due": "2026-03-04"}]
    await port.ask(AddTodoItem(shopping, "Oat milk"), timeout_s=T)
    await port.ask(CompleteTodoItem(shopping, "b"), timeout_s=T)
    still_open = await port.ask(GetTodoItems(shopping), timeout_s=T)

    # A new Home Assistant request must get its answer in the fake, and its line above: without
    # one it would surface as a KeyError inside whichever use-case test asks first.
    assert {type(request).__name__ for request in link.asked} == _requests_the_domain_exports()
    assert len(registries.entities) == len(states)
    assert one is not None
    assert one.state == "locked"
    assert missing is None
    assert [sample.state for sample in history] == ["20.5"]
    assert statistics[0].mean == 20.5
    assert len(logbook) == 1
    assert system_log == ()
    assert recognition.source is RecognitionSource.NONE
    assert events == (supper,)
    assert [day.condition for day in week][:3] == ["cloudy", "rainy", "partlycloudy"]
    assert len(week) == 7  # the house holds ten days RAW: reduced and capped as the decoder does
    assert still_open == (TodoItem("Oat milk", "item-1"),), "RAW rows, reduced as the decoder does"
    for unknown in (AddTodoItem(EntityId("todo.attic"), "x"), CompleteTodoItem(shopping, "gone")):
        with pytest.raises(HaRequestFailedError):
            await port.ask(unknown, timeout_s=T)


async def test_a_history_longer_than_its_window_keeps_the_newest_rows_as_the_real_reply() -> None:
    # "What is the temperature now" is answered from the END of this list. The fake and the codec
    # that reads Home Assistant's own reply must cut the same end off.
    link, clock, _ = _link()
    start, rows = clock.now(), list[JsonValue]()
    for reading in ("21.0", "19.5", "18.0", "22.5", "23.0"):
        await clock.advance(600)
        link.house.set_state(Elm.kitchen_temperature, reading)
        rows.append({"s": reading, "lu": clock.now().timestamp()})
    request = FetchHistory(RecorderWindow((Elm.kitchen_temperature,), start, clock.now(), 2))

    from_the_fake = await link.ask(request, timeout_s=T)
    from_home_assistant = decode(request, [{str(Elm.kitchen_temperature): rows}])

    assert [sample.state for sample in from_the_fake] == ["22.5", "23.0"], "newest, oldest first"
    assert from_the_fake == from_home_assistant


async def test_a_held_request_runs_out_of_the_time_its_caller_allowed() -> None:
    link, clock, _ = _link()
    link.hold(FetchHistory)
    window = RecorderWindow(
        (Elm.kitchen_temperature,), clock.now() - timedelta(hours=1), clock.now()
    )
    voice = asyncio.ensure_future(link.ask(FetchHistory(window), timeout_s=3.0))
    operator = asyncio.ensure_future(link.ask(FetchHistory(window), timeout_s=15.0))

    await clock.advance(3)

    # Checked before awaiting, so that a link which ignores its time limit FAILS this test
    # instead of hanging it.
    assert voice.done(), "three virtual seconds were the voice budget"
    with pytest.raises(HaRequestTimeoutError):
        await voice
    assert not operator.done(), "the same request has a longer budget in another role"
    await clock.advance(12)
    assert operator.done(), "fifteen virtual seconds were the operator budget"
    with pytest.raises(HaRequestTimeoutError):
        await operator
    assert link.timeouts == [3.0, 15.0]


async def test_a_slow_hub_carries_the_call_out_at_once_and_answers_late() -> None:
    link, clock, _ = _link()
    link.answer_late(CallService, 6.0)
    call = asyncio.ensure_future(link.ask(CallService(LIGHT_ON), timeout_s=10.0))

    await clock.advance(5.9)

    assert link.service_calls == (LIGHT_ON,), "the house changed long before the reply"
    assert not call.done()
    await clock.advance(0.1)
    assert call.done()
    await call


async def test_a_reply_later_than_the_caller_allowed_is_a_timeout_of_a_call_that_happened() -> None:
    link, clock, _ = _link()
    link.answer_late(CallService, 6.0)
    call = asyncio.ensure_future(link.ask(CallService(LIGHT_ON), timeout_s=4.5))

    await clock.advance(4.5)

    assert call.done(), "four and a half virtual seconds were all the caller allowed"
    with pytest.raises(HaRequestTimeoutError):
        await call
    assert link.service_calls == (LIGHT_ON,), "a timeout says nothing about what the house did"
    link.answer_late(CallService, 0.0)
    await link.ask(CallService(LIGHT_ON), timeout_s=4.5)  # at once again


async def test_events_are_lost_while_disconnected_and_a_reconnect_gets_a_new_id() -> None:
    link, clock, events = _link()
    link.disconnect()
    link.house.set_state(Elm.kitchen_ceiling, "on")

    new_id = link.reconnect()

    assert new_id == "fake-connection-2"
    assert [type(event) for event in events] == [LinkDown, LinkUp]
    assert events[-1] == LinkUp(new_id, clock.now())

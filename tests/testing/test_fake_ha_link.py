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
    LinkDownReason,
    LinkUp,
    RecogniseSentence,
    RecognitionSource,
    RecorderWindow,
    RegistryChanged,
    ServiceCall,
    StateChanged,
    TodoItem,
)
from haso_house.ha.commands import decode
from haso_house.ports import (
    HaLink,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
    wait_at_most,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, elm_cottage

LIGHT_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))
T = 5.0


def _link(*, connected: bool = True) -> tuple[FakeHaLink, FakeClock, list[HouseEvent]]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock, connected=connected)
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


async def test_a_service_call_changes_the_house_is_recorded_and_fires_an_event() -> None:
    link, _, events = _link()

    await link.ask(CallService(LIGHT_ON), timeout_s=T)

    assert link.service_calls == (LIGHT_ON,)
    state = link.house.state_of(Elm.kitchen_ceiling)
    assert state is not None
    assert state.state == "on"
    assert [type(event) for event in events] == [StateChanged]


async def test_a_call_on_an_unknown_entity_fails_the_way_home_assistant_would() -> None:
    link, _, _ = _link()

    with pytest.raises(HaRequestFailedError) as caught:
        await link.ask(
            CallService(ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId("light.attic"),))),
            timeout_s=T,
        )

    assert caught.value.code == "not_found"
    assert link.service_calls == ()


async def test_an_injected_failure_hits_the_next_request_of_that_type_only() -> None:
    link, _, _ = _link()
    link.fail_next(CallService, HaRequestFailedError("unknown_error"))
    link.fail_next(FetchStates, HaRequestTimeoutError(), times=2)

    with pytest.raises(HaRequestFailedError):
        await link.ask(CallService(LIGHT_ON), timeout_s=T)
    await link.ask(CallService(LIGHT_ON), timeout_s=T)
    for _ in range(2):
        with pytest.raises(HaRequestTimeoutError):
            await link.ask(FetchStates(), timeout_s=T)

    assert link.service_calls == (LIGHT_ON,), "the failed call never reached the house"
    assert len(await link.ask(FetchStates(), timeout_s=T)) > 0


async def test_a_held_request_hangs_until_released() -> None:
    link, clock, _ = _link()
    link.hold(CallService)
    call = asyncio.ensure_future(link.ask(CallService(LIGHT_ON), timeout_s=T))
    await clock.settle()
    assert not call.done()
    assert link.service_calls == ()

    link.release(CallService)
    await call

    assert link.service_calls == (LIGHT_ON,)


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


async def test_a_caller_can_still_bound_the_wait_itself() -> None:
    link, clock, _ = _link()
    link.hold(CallService)
    call = asyncio.ensure_future(
        wait_at_most(clock, link.ask(CallService(LIGHT_ON), timeout_s=30.0), 5)
    )

    await clock.advance(5)

    with pytest.raises(TimeoutError):
        await call
    assert link.service_calls == ()
    link.release(CallService)


async def test_a_disconnect_fails_requests_in_flight_and_every_later_one() -> None:
    link, clock, events = _link()
    link.hold(FetchStates)
    in_flight = asyncio.ensure_future(link.ask(FetchStates(), timeout_s=T))
    await clock.settle()

    link.disconnect(LinkDownReason.TRANSPORT_ERROR)

    with pytest.raises(HouseUnavailableError):
        await in_flight
    with pytest.raises(HouseUnavailableError):
        await link.ask(FetchRegistries(), timeout_s=T)
    assert link.connection_id is None
    assert events == [LinkDown(LinkDownReason.TRANSPORT_ERROR, clock.now())]


async def test_events_are_lost_while_disconnected_and_a_reconnect_gets_a_new_id() -> None:
    link, clock, events = _link()
    link.disconnect()
    link.house.set_state(Elm.kitchen_ceiling, "on")

    new_id = link.reconnect()

    assert new_id == "fake-connection-2"
    assert [type(event) for event in events] == [LinkDown, LinkUp]
    assert events[-1] == LinkUp(new_id, clock.now())


def test_a_link_can_start_disconnected() -> None:
    link, _, events = _link(connected=False)

    assert link.connection_id is None
    assert link.reconnect() == "fake-connection-1"
    assert [type(event) for event in events] == [LinkUp]


def test_registry_changes_are_forwarded_and_a_listener_can_unsubscribe() -> None:
    link, _, events = _link()
    extra: list[HouseEvent] = []
    unsubscribe = link.listen(extra.append)

    link.house.rename(Elm.kitchen_ceiling, EntityId("light.kitchen_main"))
    unsubscribe()
    unsubscribe()
    link.house.set_state(Elm.lounge_lamp, "on")

    assert [type(event) for event in events] == [RegistryChanged, StateChanged]
    assert [type(event) for event in extra] == [RegistryChanged]


async def test_releasing_one_request_type_leaves_the_other_held() -> None:
    link, clock, _ = _link()
    link.hold(CallService)
    link.hold(FetchStates)
    call = asyncio.ensure_future(link.ask(CallService(LIGHT_ON), timeout_s=T))
    states = asyncio.ensure_future(link.ask(FetchStates(), timeout_s=T))
    await clock.settle()

    link.release(CallService)
    await call

    assert not states.done()
    link.disconnect()
    with pytest.raises(HouseUnavailableError):
        await states


async def test_a_disconnect_does_not_disturb_a_request_that_was_already_released() -> None:
    link, clock, _ = _link()
    link.hold(FetchStates)
    states = asyncio.ensure_future(link.ask(FetchStates(), timeout_s=T))
    await clock.settle()

    link.release(FetchStates)
    link.disconnect()

    assert len(await states) > 0

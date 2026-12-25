"""Where the fake link must behave as Home Assistant's connection does, or a test on it lies.

Every request type of the domain has its answer, reduced as the real decoder reduces it. The
knobs (`hold`, `answer_late`, `fail_next`, `disconnect`) are used by the tests of the executor,
the facades and the house model, which fail when one breaks.
"""

from __future__ import annotations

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
    FetchLocation,
    FetchLogbook,
    FetchNotifyActions,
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
    NotifyPhone,
    PhonePush,
    RecogniseSentence,
    RecognitionSource,
    RecorderWindow,
    ServiceCall,
    StartSpeechScript,
    TodoItem,
)
from haso_house.ports import HaLink, HaRequestFailedError
from haso_house.testing import ELM_LATITUDE, Elm, FakeClock, FakeHaLink, elm_cottage

LIGHT_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))
T = 5.0
SHOPPING = EntityId("todo.shopping")
ALICE = "mobile_app_alice_phone"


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


async def _ask_the_households_requests(link: FakeHaLink) -> tuple[TodoItem, ...]:
    """Ask the to-do lists' and the phones' requests; answer what is still open on the list."""
    port: HaLink = link
    link.house.todo_lists[SHOPPING] = [{"summary": "Bread", "uid": "b", "due": "2026-03-04"}]
    link.house.phones[ALICE] = []
    await port.ask(AddTodoItem(SHOPPING, "Oat milk"), timeout_s=T)
    await port.ask(CompleteTodoItem(SHOPPING, "b"), timeout_s=T)
    await port.ask(NotifyPhone(ALICE, PhonePush("Supper is ready.")), timeout_s=T)
    return await port.ask(GetTodoItems(SHOPPING), timeout_s=T)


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
    located = await port.ask(FetchLocation(), timeout_s=T)
    still_open = await _ask_the_households_requests(link)
    phones = await port.ask(FetchNotifyActions(), timeout_s=T)
    await port.ask(StartSpeechScript(Elm.goodnight, "Snug", "Dinner is ready."), timeout_s=T)

    # A new Home Assistant request must get its answer in the fake, and its line above: without
    # one it would surface as a KeyError inside whichever use-case test asks first.
    assert {type(request).__name__ for request in link.asked} == _requests_the_domain_exports()
    assert len(registries.entities) == len(states)
    assert one is not None and one.state == "locked"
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
    assert (located.latitude, located.country) == (ELM_LATITUDE, "GB"), "RAW, reduced as decoded"
    assert phones == {ALICE}
    assert link.house.phones == {
        ALICE: [{"message": "Supper is ready.", "data": {"group": "haso"}}]
    }, "kept as the codec writes it"
    for unknown in (
        AddTodoItem(EntityId("todo.attic"), "x"),
        CompleteTodoItem(SHOPPING, "gone"),
        NotifyPhone("mobile_app_ben_phone", PhonePush("x")),  # a phone the house does not have
    ):
        with pytest.raises(HaRequestFailedError):
            await port.ask(unknown, timeout_s=T)


async def test_a_configuration_that_holds_no_location_fails_as_the_real_reply_does() -> None:
    link, _, _ = _link()
    link.house.core_config = {}  # what the real decoder cannot read either

    with pytest.raises(HaRequestFailedError) as unreadable:
        await link.ask(FetchLocation(), timeout_s=T)

    assert unreadable.value.code == "undecodable_reply"


async def test_a_speech_script_is_started_with_two_variables_and_never_waited_for() -> None:
    link, _, _ = _link()
    port: HaLink = link

    started = await port.ask(StartSpeechScript(Elm.goodnight, "Snug", "Hi."), timeout_s=T)
    with pytest.raises(HaRequestFailedError):
        await port.ask(StartSpeechScript(EntityId("script.attic"), "Snug", "Hi."), timeout_s=T)

    assert started is None
    assert link.house.script_runs == [(Elm.goodnight, {"room": "Snug", "message": "Hi."})]

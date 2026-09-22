"""The four roles: what each offers, its budget, what a link failure looks like, who can act."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, get_origin, get_type_hints

import pytest

from haso_house.domain import (
    AgendaWindow,
    AuditedTargets,
    CallService,
    EntityId,
    EventOrigin,
    FetchHistory,
    FetchLogbook,
    FetchState,
    FetchSystemLog,
    GetCalendarEvents,
    HaRequest,
    HouseService,
    NeverRules,
    RecorderWindow,
    ServiceCall,
    StateChanged,
)
from haso_house.ha import HouseholdHa, OperatorHa, VoiceHa, WeatherHa, WitnessHa
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseUnavailableError,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, elm_cottage, elm_policy
from tests.ha_facades.voice_rig import VoiceRig, last_hour, voice_rig

CALENDAR = EntityId("calendar.family")
KITCHEN_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))


def _public_members(facade: type[object]) -> set[str]:
    return {name for name, _ in inspect.getmembers(facade) if not name.startswith("_")}


def _today(clock: FakeClock) -> AgendaWindow:
    return AgendaWindow(clock.now(), clock.now() + timedelta(days=1))


def test_each_facade_offers_its_role_and_not_one_method_more() -> None:
    assert _public_members(VoiceHa) == {"call_service", "recognise", "history", "statistics"}
    assert _public_members(OperatorHa) == {"history", "logbook", "system_log"}
    assert _public_members(WitnessHa) == {"watch", "current_state"}
    assert _public_members(HouseholdHa) == {"calendar_events"}
    assert _public_members(WeatherHa) == {"forecast"}  # tests/ha_facades/test_weather_facade.py


def _deaf_listener(event: StateChanged) -> None:
    del event


def _example_of(annotation: object, clock: FakeClock) -> object:
    """An argument of the annotated type, pointed at the front door lock where one can be."""
    if annotation is RecorderWindow:
        return last_hour(clock, Elm.front_door)
    if annotation is AgendaWindow:
        return _today(clock)
    if annotation is EntityId:
        return Elm.front_door
    if get_origin(annotation) is Callable:
        return _deaf_listener
    raise AssertionError(f"give this test an example of {annotation!r}, then read what it proves")


@pytest.mark.parametrize("facade", [OperatorHa, WitnessHa, HouseholdHa])
async def test_whatever_a_read_only_facade_is_asked_nothing_actuates_and_the_house_is_unchanged(
    facade: Callable[[FakeHaLink], object],
) -> None:
    # EVERY public method, found by looking: one added tomorrow is exercised without being listed.
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    before = link.house.states()
    reader = facade(link)
    reads = 0

    for name in sorted(_public_members(type(reader))):
        method = getattr(reader, name)
        hints = get_type_hints(method)
        parameters = inspect.signature(method).parameters
        result = method(**{each: _example_of(hints[each], clock) for each in parameters})
        if inspect.isawaitable(result):
            reads += 1
            await result
        elif callable(result):  # `watch` hands back how to stop watching
            result()

    assert reads and len(link.asked) == reads, "every read did reach the link"
    assert not [request for request in link.asked if isinstance(request, CallService)]
    assert link.service_calls == ()
    assert link.house.states() == before


def _operator() -> tuple[OperatorHa, FakeHaLink, FakeClock]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    return OperatorHa(link), link, clock


async def test_every_read_is_answered_and_gets_fifteen_seconds() -> None:
    operator, link, clock = _operator()
    link.house.recorder.log_problem(clock.now(), "components.demo", "something broke")
    window = last_hour(clock, Elm.kitchen_temperature)

    history = await operator.history(window)
    logbook = await operator.logbook(window)
    system_log = await operator.system_log()

    assert [sample.state for sample in history] == ["20.5"]
    assert [line.entity_id for line in logbook] == [Elm.kitchen_temperature]
    assert [entry.source for entry in system_log] == ["components.demo"]
    assert link.asked == [FetchHistory(window), FetchLogbook(window), FetchSystemLog()]
    assert link.timeouts == [15.0, 15.0, 15.0]


async def test_a_held_history_read_times_out_after_fifteen_virtual_seconds_not_three() -> None:
    operator, link, clock = _operator()
    link.hold(FetchHistory)
    read = asyncio.ensure_future(operator.history(last_hour(clock, Elm.kitchen_temperature)))

    await clock.advance(3)
    assert not read.done(), "three seconds are a voice client's budget, not an operator's"
    await clock.advance(11.9)
    assert not read.done()
    await clock.advance(0.1)

    assert read.done()
    with pytest.raises(HaRequestTimeoutError):
        await read


async def test_each_facade_asks_with_the_budget_it_was_built_with() -> None:
    # The composition root sets them from the settings: a constant here would ignore the owner.
    rig = voice_rig()
    hurried = VoiceHa(
        rig.link,
        rig.view,
        NeverRules.with_additions(),
        AuditedTargets.of(elm_policy()),
        rig.telemetry,
        call_timeout_s=2.0,
        read_timeout_s=1.0,
        clock=rig.clock,
    )

    await OperatorHa(rig.link, read_timeout_s=30.0).system_log()
    await WitnessHa(rig.link, read_timeout_s=2.5).current_state(Elm.kitchen_button)
    await HouseholdHa(rig.link, read_timeout_s=4.0).calendar_events(CALENDAR, _today(rig.clock))
    await hurried.recognise("hello", "en-GB")
    await hurried.history(last_hour(rig.clock, Elm.kitchen_temperature))
    await hurried.call_service(KITCHEN_ON)

    assert rig.link.timeouts == [30.0, 2.5, 4.0, 1.0, 1.0, 2.0]


async def test_operator_reads_do_not_queue_behind_each_other() -> None:
    operator, link, clock = _operator()
    link.hold(FetchHistory)
    window = last_hour(clock, Elm.kitchen_temperature)
    reads = [asyncio.ensure_future(operator.history(window)) for _ in range(2)]

    await clock.settle()
    assert len(link.asked) == 2

    link.release(FetchHistory)
    assert [len(await read) for read in reads] == [1, 1]


type _Ask = Callable[[VoiceRig], Awaitable[object]]

_ASKS: dict[type[HaRequest[Any]], _Ask] = {
    CallService: lambda rig: rig.voice.call_service(KITCHEN_ON),
    FetchSystemLog: lambda rig: OperatorHa(rig.link).system_log(),
    FetchLogbook: lambda rig: OperatorHa(rig.link).logbook(last_hour(rig.clock, Elm.front_door)),
    FetchState: lambda rig: WitnessHa(rig.link).current_state(Elm.kitchen_button),
    GetCalendarEvents: lambda rig: HouseholdHa(rig.link).calendar_events(
        CALENDAR, _today(rig.clock)
    ),
}


@pytest.mark.parametrize(
    ("request_type", "failure"),
    [
        (CallService, "refused"),
        (CallService, "down"),
        (CallService, "dropped"),
        (FetchSystemLog, "refused"),
        (FetchLogbook, "down"),
        (FetchState, "down"),
        (GetCalendarEvents, "dropped"),
    ],
)
async def test_a_link_failure_reaches_the_caller_unchanged_and_is_nobodys_alert(
    request_type: type[HaRequest[Any]], failure: str
) -> None:
    rig = voice_rig()
    before = rig.house.states()
    refusal = HaRequestFailedError("unauthorized")
    if failure == "refused":
        rig.link.fail_next(request_type, refusal)
    elif failure == "down":
        rig.link.disconnect()
    else:
        rig.link.hold(request_type)
    asked = asyncio.ensure_future(_ASKS[request_type](rig))
    await rig.clock.settle()
    if failure == "dropped":  # in the middle of the call: whether it was carried out is unknown
        rig.link.disconnect()

    with pytest.raises(HouseError) as raised:
        await asked

    assert raised.value is refusal or type(raised.value) is HouseUnavailableError
    assert (raised.value is refusal) == (failure == "refused")
    assert len(rig.link.asked) == 1, "the facade had no objection, and it never retries"
    assert rig.link.service_calls == ()
    assert rig.house.states() == before
    assert rig.telemetry.events == [], "the two layers agreed, so this is no facade block"
    assert rig.telemetry.metrics == []


def _witness() -> tuple[WitnessHa, FakeHaLink, FakeClock]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    return WitnessHa(link), link, clock


def test_watch_forwards_state_changes_and_nothing_else() -> None:
    witness, link, _ = _witness()
    seen: list[StateChanged] = []
    witness.watch(seen.append)

    link.house.rename(Elm.lounge_lamp, EntityId("light.lounge_reading_lamp"))
    link.disconnect()
    link.reconnect()
    pressed = link.house.press(Elm.kitchen_button)

    assert seen == [pressed], "a registry change and the link going down and up are not evidence"
    assert all(type(event) is StateChanged for event in seen)


def test_the_origin_home_assistant_reported_is_kept() -> None:
    witness, link, _ = _witness()
    seen: list[StateChanged] = []
    witness.watch(seen.append)

    link.house.press(Elm.kitchen_button, origin=EventOrigin.REMOTE)
    link.house.release(Elm.kitchen_button)

    assert [event.origin for event in seen] == [EventOrigin.REMOTE, EventOrigin.LOCAL]
    assert seen[0].old_state is not None
    assert seen[0].new_state is not None
    assert (seen[0].old_state.state, seen[0].new_state.state) == ("off", "on")


def test_unsubscribing_stops_the_feed_and_can_be_repeated() -> None:
    witness, link, _ = _witness()
    seen: list[StateChanged] = []
    others: list[StateChanged] = []
    unsubscribe = witness.watch(seen.append)
    witness.watch(others.append)

    link.house.press(Elm.kitchen_button)
    unsubscribe()
    unsubscribe()
    link.house.release(Elm.kitchen_button)

    assert len(seen) == 1
    assert len(others) == 2, "one watcher leaving does not silence another"


async def test_the_live_state_comes_from_home_assistant_within_three_seconds() -> None:
    witness, link, _ = _witness()
    link.house.press(Elm.kitchen_button)

    state = await witness.current_state(Elm.kitchen_button)
    missing = await witness.current_state(EntityId("binary_sensor.attic_button"))

    assert state is not None
    assert state.state == "on"
    assert missing is None
    assert link.asked == [
        FetchState(Elm.kitchen_button),
        FetchState(EntityId("binary_sensor.attic_button")),
    ]
    assert link.timeouts == [3.0, 3.0]

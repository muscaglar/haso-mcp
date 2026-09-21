from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from haso_house.clock import wait_at_most
from haso_house.domain.ha_requests import (
    CallService,
    FetchHistory,
    FetchLogbook,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    RecogniseSentence,
)
from haso_house.domain.house_events import (
    HouseEvent,
    LinkDown,
    LinkDownReason,
    LinkUp,
    RegistryChanged,
    StateChanged,
)
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import RecorderWindow
from haso_house.domain.recognition import Recognition, RecognitionSource
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.ha_link import (
    HaLink,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
)
from haso_house.testing.elm_cottage import KITCHEN_SPEAKER_DEVICE, Elm, elm_cottage
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink

LIGHT_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))
T = 5.0


def _link(*, connected: bool = True) -> tuple[FakeHaLink, FakeClock, list[HouseEvent]]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock, connected=connected)
    events: list[HouseEvent] = []
    link.listen(events.append)
    return link, clock, events


def test_the_fake_link_is_a_ha_link() -> None:
    link: HaLink = _link()[0]

    assert link.connection_id == "fake-connection-1"


async def test_every_request_type_is_answered_with_its_typed_reply() -> None:
    link, clock, _ = _link()
    window = RecorderWindow(
        (Elm.kitchen_temperature,), clock.now() - timedelta(hours=1), clock.now()
    )

    registries = await link.ask(FetchRegistries(), timeout_s=T)
    states = await link.ask(FetchStates(), timeout_s=T)
    one = await link.ask(FetchState(Elm.front_door), timeout_s=T)
    missing = await link.ask(FetchState(EntityId("light.attic")), timeout_s=T)
    history = await link.ask(FetchHistory(window), timeout_s=T)
    statistics = await link.ask(FetchStatistics(window), timeout_s=T)
    logbook = await link.ask(FetchLogbook(window), timeout_s=T)
    system_log = await link.ask(FetchSystemLog(), timeout_s=T)
    recognition = await link.ask(RecogniseSentence("hello there", "en-GB"), timeout_s=T)

    assert len(registries.entities) == len(states)
    assert one is not None
    assert one.state == "locked"
    assert missing is None
    assert [sample.state for sample in history] == ["20.5"]
    assert statistics[0].mean == 20.5
    assert len(logbook) == 1
    assert system_log == ()
    assert recognition.source is RecognitionSource.NONE
    assert len(link.asked) == 9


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


async def test_a_sentence_without_an_area_needs_a_device_for_context() -> None:
    link, _, _ = _link()
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    link.house.script_sentence("Turn on the lights", heard, needs_area_context=True)

    without = await link.ask(RecogniseSentence("turn on the lights", "en-GB"), timeout_s=T)
    within = await link.ask(
        RecogniseSentence("turn on the lights", "en-GB", KITCHEN_SPEAKER_DEVICE), timeout_s=T
    )

    assert without.source is RecognitionSource.NONE
    assert within == heard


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

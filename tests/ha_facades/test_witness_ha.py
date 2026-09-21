"""WitnessHa shows state changes with their origin and one live state, and changes nothing."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.evidence import EventOrigin
from haso_house.domain.ha_requests import FetchState
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId
from haso_house.ha.witness_ha import WitnessHa
from haso_house.ports.ha_link import HaRequestTimeoutError, HouseUnavailableError
from haso_house.testing.elm_cottage import Elm, elm_cottage
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink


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


async def test_a_held_state_read_times_out_on_its_own_budget() -> None:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    witness = WitnessHa(link, read_timeout_s=2.0)
    link.hold(FetchState)
    read = asyncio.ensure_future(witness.current_state(Elm.kitchen_button))

    await clock.advance(1.9)
    assert not read.done()
    await clock.advance(0.1)

    assert read.done()
    with pytest.raises(HaRequestTimeoutError):
        await read
    assert link.timeouts == [2.0]


async def test_a_lost_connection_reaches_the_caller() -> None:
    witness, link, _ = _witness()
    link.disconnect()

    with pytest.raises(HouseUnavailableError):
        await witness.current_state(Elm.kitchen_button)


async def test_nothing_a_witness_can_do_changes_the_house() -> None:
    witness, link, _ = _witness()
    before = link.house.states()

    witness.watch(lambda _: None)()
    await witness.current_state(Elm.front_door)

    assert link.service_calls == ()
    assert link.house.states() == before

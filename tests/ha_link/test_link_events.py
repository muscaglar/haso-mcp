"""What listeners hear from the link, and what a bad event or a bad listener cannot break."""

from __future__ import annotations

import pytest

from haso_house.domain.evidence import EventOrigin
from haso_house.domain.ha_requests import FetchStates
from haso_house.domain.house_events import HouseEvent, RegistryChanged, RegistryKind, StateChanged
from haso_house.domain.json_types import JsonObject
from haso_house.ha import link as link_module
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from tests.ha_link.ha_payloads import state_changed_data
from tests.ha_link.harness import Harness

BUTTON = "binary_sensor.kitchen_confirm_button"


def state_changes(events: list[HouseEvent]) -> list[StateChanged]:
    return [event for event in events if isinstance(event, StateChanged)]


@pytest.mark.parametrize(
    ("reported", "origin"), [("LOCAL", EventOrigin.LOCAL), ("REMOTE", EventOrigin.REMOTE)]
)
async def test_a_state_change_reaches_listeners_with_the_origin_exactly_as_reported(
    harness: Harness, reported: str, origin: EventOrigin
) -> None:
    async with harness.running():
        harness.transport.push_event(
            "state_changed", state_changed_data(BUTTON, "off", "on"), origin=reported
        )
        await harness.until(lambda: len(harness.events) > 1)

    (change,) = state_changes(harness.events)
    assert change.entity_id == BUTTON
    assert change.origin is origin


async def test_registry_updates_reach_listeners_in_the_order_home_assistant_sent_them(
    harness: Harness,
) -> None:
    async with harness.running():
        harness.transport.push_event("area_registry_updated", {"action": "create"})
        harness.transport.push_event("label_registry_updated", {"action": "update"})
        await harness.until(lambda: len(harness.events) > 2)

    changed = [event.registry for event in harness.events if isinstance(event, RegistryChanged)]
    assert changed == [RegistryKind.AREA, RegistryKind.LABEL]


async def test_an_undecodable_event_is_dropped_and_said_so_and_the_loop_lives_on(
    harness: Harness,
) -> None:
    harness.transport.answer("get_states", [])

    async with harness.running():
        harness.transport.push_event(
            "state_changed", state_changed_data(BUTTON, "off", "on"), origin=None
        )
        harness.transport.push_event("state_changed", {"entity_id": "Button.Odd-One"})
        harness.transport.push_frame(
            {"id": 1, "type": "event", "event": {"event_type": "a_stranger"}}
        )
        harness.transport.push_frame({"type": "pong", "id": 77})
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "on", "off"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()

    dropped = harness.telemetry.events_named(LogEvent.HA_EVENT_DROPPED)
    assert [event.fields for event in dropped] == [{"error_type": "HaDecodeError"}] * 2
    assert dropped[0].level is LogLevel.WARNING
    assert dropped[0].context == {"ha_connection_id": "connection-1"}
    assert BUTTON not in repr(harness.telemetry.events)


async def test_even_a_bug_in_the_codec_cannot_end_the_receive_loop(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Events are third-party data. Whatever one manages to break, the house stays reachable.
    real = link_module.decode_event

    def buggy(frame: JsonObject) -> StateChanged | RegistryChanged | None:
        if "poison" in repr(frame):
            raise RecursionError("a bug nobody has found yet")
        return real(frame)

    monkeypatch.setattr(link_module, "decode_event", buggy)

    async with harness.running():
        harness.transport.push_event("state_changed", {"poison": True})
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

    (dropped,) = harness.telemetry.events_named(LogEvent.HA_EVENT_DROPPED)
    assert dropped.fields == {"error_type": "RecursionError"}


async def test_a_listener_that_raises_breaks_neither_the_others_nor_the_connection(
    harness: Harness,
) -> None:
    def faulty(event: HouseEvent) -> None:
        raise LookupError("a bug in a listener")

    after: list[HouseEvent] = []
    harness.link.listen(faulty)
    harness.link.listen(after.append)
    harness.transport.answer("get_states", [])

    async with harness.running():
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "on", "off"))
        await harness.until(lambda: len(state_changes(after)) == 2)

        assert harness.link.connection_id == "connection-1"
        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()

    assert len(state_changes(harness.events)) == 2
    failures = harness.telemetry.events_named(LogEvent.HA_EVENT_DROPPED)
    assert {event.fields["error_type"] for event in failures} == {"LookupError"}
    assert "a bug in a listener" not in repr(harness.telemetry.events)


async def test_events_are_not_delivered_to_a_listener_that_unsubscribed(harness: Harness) -> None:
    heard: list[HouseEvent] = []
    unsubscribe = harness.link.listen(heard.append)

    async with harness.running():
        unsubscribe()
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

    assert state_changes(heard) == []

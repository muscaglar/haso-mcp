"""Subscriptions, and how a pushed frame becomes a house event (or is refused)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from haso_house.domain.evidence import EventOrigin
from haso_house.domain.house_events import RegistryChanged, RegistryKind, StateChanged
from haso_house.ha.commands.errors import HaDecodeError
from haso_house.ha.commands.events import decode_event, subscription_frames
from tests.ha_link.ha_payloads import ELM_TIME, state_changed_data

BUTTON = "binary_sensor.kitchen_confirm_button"


def event_frame(event_type: str, data: Any, **fields: Any) -> dict[str, Any]:
    event = {"event_type": event_type, "data": data, "origin": "LOCAL", "time_fired": ELM_TIME}
    return {"id": 1, "type": "event", "event": {**event, **fields}}


def test_the_link_subscribes_to_state_changes_and_the_four_registries() -> None:
    assert subscription_frames() == (
        {"type": "subscribe_events", "event_type": "state_changed"},
        {"type": "subscribe_events", "event_type": "entity_registry_updated"},
        {"type": "subscribe_events", "event_type": "device_registry_updated"},
        {"type": "subscribe_events", "event_type": "area_registry_updated"},
        {"type": "subscribe_events", "event_type": "label_registry_updated"},
    )


def test_a_state_change_carries_both_states_and_the_time_it_fired() -> None:
    event = decode_event(event_frame("state_changed", state_changed_data(BUTTON, "off", "on")))

    assert isinstance(event, StateChanged)
    assert event.entity_id == BUTTON
    assert event.old_state is not None
    assert event.new_state is not None
    assert (event.old_state.state, event.new_state.state) == ("off", "on")
    assert event.fired_at == datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("reported", "origin"),
    [("LOCAL", EventOrigin.LOCAL), ("REMOTE", EventOrigin.REMOTE), ("remote", EventOrigin.REMOTE)],
)
def test_the_origin_is_carried_exactly_as_reported(reported: str, origin: EventOrigin) -> None:
    frame = event_frame("state_changed", state_changed_data(BUTTON, "off", "on"), origin=reported)

    event = decode_event(frame)

    assert isinstance(event, StateChanged)
    assert event.origin is origin


@pytest.mark.parametrize("reported", [None, "", "SOMEWHERE", 5])
def test_a_missing_or_unknown_origin_is_never_read_as_local(reported: object) -> None:
    # Only LOCAL events count as witness evidence: a default here would favour a forged event.
    frame = event_frame("state_changed", state_changed_data(BUTTON, "off", "on"), origin=reported)

    with pytest.raises(HaDecodeError):
        decode_event(frame)


def test_an_entity_that_appears_or_goes_away_has_no_state_on_that_side() -> None:
    appeared = decode_event(event_frame("state_changed", state_changed_data(BUTTON, None, "off")))
    removed = decode_event(event_frame("state_changed", state_changed_data(BUTTON, "off", None)))

    assert isinstance(appeared, StateChanged)
    assert isinstance(removed, StateChanged)
    assert appeared.old_state is None
    assert removed.new_state is None


@pytest.mark.parametrize(
    ("event_type", "registry"),
    [
        ("entity_registry_updated", RegistryKind.ENTITY),
        ("device_registry_updated", RegistryKind.DEVICE),
        ("area_registry_updated", RegistryKind.AREA),
        ("label_registry_updated", RegistryKind.LABEL),
    ],
)
def test_a_registry_update_says_which_registry_changed(
    event_type: str, registry: RegistryKind
) -> None:
    event = decode_event(event_frame(event_type, {"action": "update"}))

    assert event == RegistryChanged(registry, datetime(2026, 3, 2, 8, 0, tzinfo=UTC))


@pytest.mark.parametrize(
    "frame",
    [
        {"id": 1, "type": "result", "success": True, "result": None},
        {"id": 1, "type": "event"},
        {"id": 1, "type": "event", "event": "not an object"},
        event_frame("call_service", {"domain": "light"}),
        event_frame("", {}),
        {"id": 1, "type": "event", "event": {"event_type": 7}},
    ],
)
def test_a_frame_that_is_not_one_of_our_events_is_none(frame: dict[str, Any]) -> None:
    assert decode_event(frame) is None


@pytest.mark.parametrize(
    "frame",
    [
        event_frame("state_changed", "not an object"),
        event_frame("state_changed", {"old_state": None, "new_state": None}),
        event_frame("state_changed", {"entity_id": "Light.Odd-One", "old_state": None}),
        event_frame("state_changed", {"entity_id": BUTTON, "new_state": "not a state"}),
        event_frame("state_changed", state_changed_data(BUTTON, "off", "on"), time_fired="noon"),
        event_frame("state_changed", state_changed_data(BUTTON, "off", "on"), time_fired=None),
        event_frame("area_registry_updated", {}, time_fired="0001-01-01T00:00:00+23:59"),
        event_frame("entity_registry_updated", {}, time_fired="noon"),
    ],
)
def test_one_of_our_events_that_cannot_be_read_is_refused(frame: dict[str, Any]) -> None:
    with pytest.raises(HaDecodeError):
        decode_event(frame)


def test_an_event_that_names_one_entity_and_carries_anothers_state_is_refused() -> None:
    data = state_changed_data("light.lounge_lamp", "off", "on")
    data["entity_id"] = BUTTON

    with pytest.raises(HaDecodeError, match="another entity"):
        decode_event(event_frame("state_changed", data))

"""The frames of a connection as the codec reads them: authentication, replies and events.

The frames the link SENDS (credential, numbering, subscriptions) are asserted where they leave:
`test_link_lifecycle.py` and `test_conversation.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from haso_house.domain import EventOrigin, RegistryChanged, RegistryKind, StateChanged
from haso_house.ha.commands import (
    UNKNOWN_ERROR,
    ErrorFrame,
    HaDecodeError,
    ResultFrame,
    decode_event,
    ha_version,
    is_auth_invalid,
    is_auth_ok,
    is_auth_required,
    read_reply,
)
from tests.ha_link.harness import ELM_TIME, state_changed_data


def test_the_three_authentication_frames_are_told_apart() -> None:
    required = {"type": "auth_required", "ha_version": "2026.8.1"}
    accepted = {"type": "auth_ok", "ha_version": "2026.8.1"}
    refused = {"type": "auth_invalid", "message": "Invalid access token or password"}

    assert is_auth_required(required)
    assert not is_auth_required(accepted)
    assert is_auth_ok(accepted)
    assert not is_auth_ok(refused)
    assert is_auth_invalid(refused)
    assert not is_auth_invalid(accepted)


@pytest.mark.parametrize("version", ["2026.8.1", "2026.9.0b3", "2027.1.0.dev0"])
def test_a_version_shaped_word_is_reported(version: str) -> None:
    assert ha_version({"type": "auth_ok", "ha_version": version}) == version


@pytest.mark.parametrize("version", ["", "a sentence, not a version", "x" * 65, 2026, None])
def test_anything_else_in_the_version_field_is_dropped_before_it_reaches_a_log(
    version: Any,
) -> None:
    assert ha_version({"type": "auth_ok", "ha_version": version}) is None


def _reply(message_id: object = 3, **fields: Any) -> dict[str, Any]:
    return {"id": message_id, "type": "result", **fields}


_NOT_A_SHORT_CODE: list[Any] = [
    None,
    "not an object",
    {"message": "no code at all"},
    {"code": 500},
    {"code": "a sentence smuggled into the code field"},
    {"code": "x" * 65},
]


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        pytest.param(_reply(7, success=True, result=[1, 2]), ResultFrame(7, [1, 2]), id="a-result"),
        pytest.param(
            _reply(9, success=False, error={"code": "unauthorized", "message": "ask Elm Cottage"}),
            ErrorFrame(9, "unauthorized"),
            id="an-error-keeps-the-short-code-and-drops-the-message",
        ),
        *[
            pytest.param(_reply(success=False, error=error), ErrorFrame(3, UNKNOWN_ERROR))
            for error in _NOT_A_SHORT_CODE
        ],
        pytest.param(_reply(4), ErrorFrame(4, UNKNOWN_ERROR), id="no-explicit-success-is-an-error"),
        pytest.param({"id": 3, "type": "event", "event": {}}, None, id="an-event"),
        pytest.param({"id": 3, "type": "pong"}, None, id="a-pong"),
        pytest.param({"type": "result", "success": True, "result": None}, None, id="no-number"),
        pytest.param(_reply("3", success=True, result=None), None, id="a-number-as-text"),
        pytest.param(_reply(True, success=True, result=None), None, id="a-boolean-for-a-number"),
    ],
)
def test_a_frame_is_read_as_a_result_an_error_with_a_short_code_or_no_reply_at_all(
    frame: dict[str, Any], expected: ResultFrame | ErrorFrame | None
) -> None:
    reply = read_reply(frame)

    assert reply == expected
    assert "Elm Cottage" not in repr(reply)  # free text is third-party content: it stops here


BUTTON = "binary_sensor.kitchen_confirm_button"


def event_frame(event_type: str, data: Any, **fields: Any) -> dict[str, Any]:
    event = {"event_type": event_type, "data": data, "origin": "LOCAL", "time_fired": ELM_TIME}
    return {"id": 1, "type": "event", "event": {**event, **fields}}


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

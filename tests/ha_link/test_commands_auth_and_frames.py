"""The authentication frames, and the envelope every command and reply travels in."""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.ha.commands import auth
from haso_house.ha.commands.frames import (
    UNKNOWN_ERROR,
    ErrorFrame,
    ResultFrame,
    numbered,
    read_reply,
)


def test_the_credential_is_presented_as_an_access_token() -> None:
    assert auth.auth_frame("elm-token") == {"type": "auth", "access_token": "elm-token"}


def test_the_three_authentication_frames_are_told_apart() -> None:
    required = {"type": "auth_required", "ha_version": "2026.8.1"}
    accepted = {"type": "auth_ok", "ha_version": "2026.8.1"}
    refused = {"type": "auth_invalid", "message": "Invalid access token or password"}

    assert auth.is_auth_required(required)
    assert not auth.is_auth_required(accepted)
    assert auth.is_auth_ok(accepted)
    assert not auth.is_auth_ok(refused)
    assert auth.is_auth_invalid(refused)
    assert not auth.is_auth_invalid(accepted)


@pytest.mark.parametrize("version", ["2026.8.1", "2026.9.0b3", "2027.1.0.dev0"])
def test_a_version_shaped_word_is_reported(version: str) -> None:
    assert auth.ha_version({"type": "auth_ok", "ha_version": version}) == version


@pytest.mark.parametrize("version", ["", "a sentence, not a version", "x" * 65, 2026, None])
def test_anything_else_in_the_version_field_is_dropped_before_it_reaches_a_log(
    version: Any,
) -> None:
    assert auth.ha_version({"type": "auth_ok", "ha_version": version}) is None


def test_the_supervisor_address_is_the_core_proxy() -> None:
    assert auth.SUPERVISOR_CORE_WEBSOCKET == "ws://supervisor/core/websocket"


def test_a_frame_is_numbered_without_changing_the_frame_it_was_given() -> None:
    frame = {"type": "get_states"}

    assert numbered(frame, 7) == {"type": "get_states", "id": 7}
    assert frame == {"type": "get_states"}


def test_a_successful_reply_carries_its_number_and_its_result() -> None:
    reply = read_reply({"id": 7, "type": "result", "success": True, "result": [1, 2]})

    assert reply == ResultFrame(7, [1, 2])


def test_an_error_reply_keeps_the_short_code_and_drops_the_message() -> None:
    frame = {
        "id": 9,
        "type": "result",
        "success": False,
        "error": {"code": "unauthorized", "message": "Unauthorized: ask the owner of Elm Cottage"},
    }

    reply = read_reply(frame)

    assert reply == ErrorFrame(9, "unauthorized")
    assert "Elm Cottage" not in repr(reply)


@pytest.mark.parametrize(
    "error",
    [
        None,
        "not an object",
        {"message": "no code at all"},
        {"code": 500},
        {"code": "a sentence smuggled into the code field"},
        {"code": "x" * 65},
    ],
)
def test_a_code_that_is_not_a_short_code_is_reported_as_unknown(error: Any) -> None:
    frame = {"id": 3, "type": "result", "success": False, "error": error}

    assert read_reply(frame) == ErrorFrame(3, UNKNOWN_ERROR)


@pytest.mark.parametrize(
    "frame",
    [
        {"id": 3, "type": "event", "event": {}},
        {"id": 3, "type": "pong"},
        {"type": "result", "success": True, "result": None},
        {"id": "3", "type": "result", "success": True, "result": None},
        {"id": True, "type": "result", "success": True, "result": None},
    ],
)
def test_a_frame_that_is_not_a_numbered_result_is_not_a_reply(frame: dict[str, Any]) -> None:
    assert read_reply(frame) is None


def test_a_reply_without_an_explicit_success_is_an_error() -> None:
    assert read_reply({"id": 4, "type": "result"}) == ErrorFrame(4, UNKNOWN_ERROR)

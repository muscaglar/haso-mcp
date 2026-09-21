"""The scripted Home Assistant behaves like the real one where the link depends on it."""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.ha.testing.fake_ha import ScriptedTransport
from haso_house.ha.transport import PeerClosedError, TransportError, WsConnection

AUTH = {"type": "auth", "access_token": "elm-token"}


async def authenticated(transport: ScriptedTransport) -> WsConnection:
    connection = await transport.connect("ws://homeassistant.test/api/websocket")
    assert (await connection.receive())["type"] == "auth_required"
    await connection.send(AUTH)
    assert (await connection.receive())["type"] == "auth_ok"
    return connection


async def test_it_asks_for_a_credential_first_and_reports_its_version() -> None:
    transport = ScriptedTransport(ha_version="2027.1.0")

    connection = await transport.connect("ws://homeassistant.test/api/websocket")

    assert await connection.receive() == {"type": "auth_required", "ha_version": "2027.1.0"}
    assert transport.urls == ["ws://homeassistant.test/api/websocket"]
    assert transport.connections == 1


async def test_a_refused_credential_gets_auth_invalid_with_a_free_text_message() -> None:
    transport = ScriptedTransport()
    transport.reject_auth("Invalid access token or password")
    connection = await transport.connect("ws://homeassistant.test/api/websocket")
    await connection.receive()

    await connection.send(AUTH)

    assert await connection.receive() == {
        "type": "auth_invalid",
        "message": "Invalid access token or password",
    }


async def test_a_command_before_authentication_makes_it_hang_up() -> None:
    transport = ScriptedTransport()
    connection = await transport.connect("ws://homeassistant.test/api/websocket")
    await connection.receive()

    await connection.send({"id": 1, "type": "get_states"})

    with pytest.raises(PeerClosedError):
        await connection.receive()


async def test_scripted_results_errors_and_unknown_commands_are_answered_under_their_id() -> None:
    transport = ScriptedTransport()
    transport.answer("get_states", [])
    transport.answer(
        "config/entity_registry/get_entries", lambda frame: {"asked": frame["entity_ids"]}
    )
    transport.fail("system_log/list", "unauthorized", "Unauthorized")
    connection = await authenticated(transport)

    await connection.send({"id": 1, "type": "get_states"})
    await connection.send(
        {"id": 2, "type": "config/entity_registry/get_entries", "entity_ids": ["light.a"]}
    )
    await connection.send({"id": 3, "type": "system_log/list"})
    await connection.send({"id": 4, "type": "never/heard_of"})

    assert await connection.receive() == {"id": 1, "type": "result", "success": True, "result": []}
    assert (await connection.receive())["result"] == {"asked": ["light.a"]}
    assert await connection.receive() == {
        "id": 3,
        "type": "result",
        "success": False,
        "error": {"code": "unauthorized", "message": "Unauthorized"},
    }
    assert (await connection.receive())["error"] == {
        "code": "unknown_command",
        "message": "Unknown command.",
    }
    assert [frame["type"] for frame in transport.sent] == [
        "auth",
        "get_states",
        "config/entity_registry/get_entries",
        "system_log/list",
        "never/heard_of",
    ]
    assert transport.sent_of("get_states") == [{"id": 1, "type": "get_states"}]


async def test_an_id_that_does_not_increase_is_refused_as_home_assistant_does() -> None:
    transport = ScriptedTransport()
    transport.answer("get_states", [])
    connection = await authenticated(transport)

    await connection.send({"id": 5, "type": "get_states"})
    await connection.send({"id": 5, "type": "get_states"})
    await connection.receive()

    error: Any = (await connection.receive())["error"]
    assert error["code"] == "id_reuse"


async def test_events_only_reach_a_connection_that_subscribed_to_their_type() -> None:
    transport = ScriptedTransport()
    connection = await authenticated(transport)

    assert not transport.push_event("state_changed", {"entity_id": "light.lounge_lamp"})
    await connection.send({"id": 1, "type": "subscribe_events", "event_type": "state_changed"})
    assert (await connection.receive())["success"] is True
    assert transport.push_event(
        "state_changed", {"entity_id": "light.lounge_lamp"}, origin="REMOTE"
    )
    assert not transport.push_event("area_registry_updated", {})

    frame: Any = await connection.receive()
    assert frame["id"] == 1
    assert frame["event"]["origin"] == "REMOTE"


async def test_nothing_is_pushed_or_dropped_before_there_is_a_connection() -> None:
    transport = ScriptedTransport()

    assert not transport.push_event("state_changed", {})
    transport.push_frame({"type": "pong"})
    transport.drop()

    assert transport.open_connections == 0


async def test_a_drop_is_received_after_what_was_already_queued_and_then_for_ever() -> None:
    transport = ScriptedTransport()
    connection = await authenticated(transport)
    transport.push_frame({"type": "pong"})

    transport.drop(clean=False)

    assert await connection.receive() == {"type": "pong"}
    for _ in range(2):
        with pytest.raises(TransportError) as failure:
            await connection.receive()
        assert not isinstance(failure.value, PeerClosedError)
    with pytest.raises(TransportError):
        await connection.send({"id": 1, "type": "get_states"})


async def test_refused_connections_fail_and_closed_ones_are_counted() -> None:
    transport = ScriptedTransport()
    transport.refuse_connections(1)

    with pytest.raises(TransportError):
        await transport.connect("ws://homeassistant.test/api/websocket")
    connection = await transport.connect("ws://homeassistant.test/api/websocket")

    assert (transport.connections, transport.open_connections) == (1, 1)
    await connection.close()
    assert transport.open_connections == 0
    with pytest.raises(TransportError):
        await connection.send(AUTH)

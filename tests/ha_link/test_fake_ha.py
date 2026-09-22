"""The two habits of the scripted Home Assistant that other tests lean on.

Were the double to accept a repeated id, or to push events nobody subscribed to, the link's
ordering and re-subscription tests would pass whatever the link did.
"""

from __future__ import annotations

from typing import Any

from haso_house.ha import WsConnection
from tests.ha_link.scripted_transport import ScriptedTransport

AUTH = {"type": "auth", "access_token": "elm-token"}


async def authenticated(transport: ScriptedTransport) -> WsConnection:
    connection = await transport.connect("ws://homeassistant.test/api/websocket")
    assert (await connection.receive())["type"] == "auth_required"
    await connection.send(AUTH)
    assert (await connection.receive())["type"] == "auth_ok"
    return connection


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

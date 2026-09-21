"""The websockets adapter against the real library, over a loopback socket.

Marked `live`: it binds a local port, which the default (hermetic, socket-free) run never does.
Run it with `pytest --run-live tests/ha_link/test_transport_live.py`.
"""

from __future__ import annotations

import json

import pytest
from websockets.asyncio.server import ServerConnection, serve

from haso_house.ha.transport import PeerClosedError, WebsocketsTransport

pytestmark = pytest.mark.live


async def test_frames_cross_a_real_socket_and_an_orderly_close_is_told_apart() -> None:
    received: list[str] = []

    async def home_assistant(socket: ServerConnection) -> None:
        await socket.send('{"type": "auth_required", "ha_version": "2026.8.1"}')
        received.append(str(await socket.recv()))
        # Returning closes the connection in an orderly way.

    async with serve(home_assistant, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        connection = await WebsocketsTransport().connect(f"ws://127.0.0.1:{port}")

        assert await connection.receive() == {"type": "auth_required", "ha_version": "2026.8.1"}
        await connection.send({"type": "auth", "access_token": "elm-token"})
        with pytest.raises(PeerClosedError):
            await connection.receive()
        await connection.close()

    assert json.loads(received[0]) == {"type": "auth", "access_token": "elm-token"}

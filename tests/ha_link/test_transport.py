"""The websockets adapter, driven through an injected connector; one live test needs --run-live."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from types import MappingProxyType
from typing import Any

import pytest
from websockets.asyncio.client import connect as library_connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.client import ClientProtocol
from websockets.datastructures import Headers
from websockets.exceptions import (
    ConnectionClosedError,
    ConnectionClosedOK,
    InvalidStatus,
    InvalidURI,
)
from websockets.frames import Close
from websockets.http11 import Response
from websockets.protocol import State
from websockets.uri import parse_uri

from haso_house.ha.transport import (
    MAX_FRAME_BYTES,
    VENDOR_LOGGER,
    DirectConnect,
    PeerClosedError,
    TransportError,
    WebsocketsTransport,
    WsTransport,
    quiet_vendor_logger,
)

ELM_URL = "ws://homeassistant.test/api/websocket"
SECRET_URL = "ws://resident:hunter2@homeassistant.test:8123/api/websocket"
AUTH_FRAME = b'{"type": "auth", "access_token": "elm-cottage-long-lived-test-token"}'


class FakeSocket:
    """What the library's connection looks like to the adapter."""

    def __init__(self, *incoming: str | bytes | Exception) -> None:
        self.incoming = list(incoming)
        self.sent: list[str] = []
        self.closed = False
        self.fail_with: Exception | None = None

    async def send(self, message: str) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append(message)

    async def recv(self) -> str | bytes:
        item = self.incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.closed = True


class FakeConnector:
    """Stands in for the library's `connect` and remembers how it was called."""

    def __init__(self, outcome: FakeSocket | Exception) -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, uri: str, **options: Any) -> FakeSocket:
        self.calls.append((uri, options))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_the_adapter_is_a_transport() -> None:
    transport: WsTransport = WebsocketsTransport()

    assert transport is not None


async def test_the_connection_is_made_directly_with_room_for_a_whole_state_dump() -> None:
    connector = FakeConnector(FakeSocket())

    await WebsocketsTransport(connector=connector).connect(ELM_URL)

    ((uri, options),) = connector.calls
    assert uri == ELM_URL
    # The credentialed connection never goes through a proxy taken from the environment.
    assert options["proxy"] is None
    assert options["max_size"] == MAX_FRAME_BYTES
    # Keepalive is what ends the wait for the next frame of a peer that silently went away.
    assert (options["ping_interval"], options["ping_timeout"]) == (20.0, 20.0)


async def test_opening_has_no_timer_of_its_own_so_that_the_links_timer_names_the_cause() -> None:
    # Two timers of ten seconds would race, and a black-holed port would be reported as a
    # transport error by one attempt and as a timeout by the next.
    connector = FakeConnector(FakeSocket())

    await WebsocketsTransport(connector=connector).connect(ELM_URL)

    assert connector.calls[0][1]["open_timeout"] is None


async def test_the_library_gets_a_logger_that_stays_quiet_whatever_the_log_level_is(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)  # the root logger, as `log_level: debug` sets it
    caplog.set_level(logging.DEBUG, logger=VENDOR_LOGGER)  # and even this one, by name
    connector = FakeConnector(FakeSocket())

    await WebsocketsTransport(connector=connector).connect(ELM_URL)

    logger = connector.calls[0][1]["logger"]
    assert isinstance(logger, logging.Logger)
    assert not logger.isEnabledFor(logging.INFO)
    assert logger.isEnabledFor(logging.WARNING)  # its warnings and errors still reach the log


def test_with_that_logger_the_library_itself_logs_no_frame(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The library's sans-I/O protocol is what writes "> TEXT ..." lines: no socket is needed.
    caplog.set_level(logging.DEBUG)

    ClientProtocol(parse_uri(ELM_URL), state=State.OPEN).send_text(AUTH_FRAME)
    assert "access_token" in caplog.text  # the library's own logger: this is the leak

    caplog.clear()
    quiet = ClientProtocol(parse_uri(ELM_URL), state=State.OPEN, logger=quiet_vendor_logger())
    quiet.send_text(AUTH_FRAME)
    quiet.receive_data(b"\x81\x02{}")  # and one frame from the other side
    assert caplog.text == ""


def test_a_redirect_of_the_opening_handshake_is_never_followed() -> None:
    # Whoever answers is handed the credential, so only the configured address may answer.
    elsewhere = "ws://elsewhere.test/api/websocket"
    redirect = InvalidStatus(Response(302, "Found", Headers({"Location": elsewhere})))

    assert library_connect(ELM_URL).process_redirect(redirect) == elsewhere  # what it would do
    assert DirectConnect(ELM_URL).process_redirect(redirect) is redirect
    assert inspect.signature(WebsocketsTransport).parameters["connector"].default is DirectConnect


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionRefusedError("refused by " + SECRET_URL),
        TimeoutError("timed out opening " + SECRET_URL),
        InvalidURI(SECRET_URL, "userinfo is not welcome"),
    ],
)
async def test_a_failed_connection_is_a_transport_error_that_never_repeats_the_address(
    failure: Exception,
) -> None:
    transport = WebsocketsTransport(connector=FakeConnector(failure))

    with pytest.raises(TransportError) as refusal:
        await transport.connect(SECRET_URL)

    assert type(failure).__name__ in str(refusal.value)
    assert "hunter2" not in str(refusal.value)
    assert "homeassistant.test" not in str(refusal.value)


async def test_frames_go_out_as_json_even_when_they_hold_frozen_values() -> None:
    socket = FakeSocket()
    connection = await WebsocketsTransport(connector=FakeConnector(socket)).connect("ws://x.test")
    frame = MappingProxyType(
        {"type": "call_service", "service_data": MappingProxyType({"position": 40}), "ids": (1, 2)}
    )

    await connection.send(frame)

    assert json.loads(socket.sent[0]) == {
        "type": "call_service",
        "service_data": {"position": 40},
        "ids": [1, 2],
    }


async def test_something_json_cannot_express_is_a_programming_error_not_a_transport_error() -> None:
    connection = await WebsocketsTransport(connector=FakeConnector(FakeSocket())).connect(
        "ws://x.test"
    )

    unwritable: Any = {"when": object()}
    with pytest.raises(TypeError):
        await connection.send(unwritable)


async def test_text_and_binary_frames_are_both_read_as_json_objects() -> None:
    socket = FakeSocket('{"type": "auth_required"}', b'{"type": "auth_ok"}')
    connection = await WebsocketsTransport(connector=FakeConnector(socket)).connect("ws://x.test")

    assert await connection.receive() == {"type": "auth_required"}
    assert await connection.receive() == {"type": "auth_ok"}


@pytest.mark.parametrize("message", ["not json", "[1, 2]", '"text"', "null"])
async def test_a_peer_that_sends_anything_but_a_json_object_fails_the_connection(
    message: str,
) -> None:
    socket = FakeSocket(message)
    connection = await WebsocketsTransport(connector=FakeConnector(socket)).connect("ws://x.test")

    with pytest.raises(TransportError) as refusal:
        await connection.receive()

    assert message not in str(refusal.value)


async def test_an_orderly_close_by_the_peer_is_told_apart_from_a_failure() -> None:
    orderly = ConnectionClosedOK(Close(1001, "going away"), None)
    abrupt = ConnectionClosedError(None, None)
    socket = FakeSocket(orderly, abrupt, OSError("connection reset by " + SECRET_URL))
    connection = await WebsocketsTransport(connector=FakeConnector(socket)).connect("ws://x.test")

    with pytest.raises(PeerClosedError):
        await connection.receive()
    with pytest.raises(TransportError) as failure:
        await connection.receive()
    assert not isinstance(failure.value, PeerClosedError)
    with pytest.raises(TransportError) as reset:
        await connection.receive()
    assert "hunter2" not in str(reset.value)


async def test_a_send_on_a_dead_connection_is_a_transport_error() -> None:
    socket = FakeSocket()
    connection = await WebsocketsTransport(connector=FakeConnector(socket)).connect("ws://x.test")
    socket.fail_with = ConnectionClosedError(None, None)

    with pytest.raises(TransportError, match="ConnectionClosedError"):
        await connection.send({"type": "get_states"})


async def test_close_closes_and_never_raises_on_a_connection_that_is_already_gone() -> None:
    socket = FakeSocket()
    connection = await WebsocketsTransport(connector=FakeConnector(socket)).connect("ws://x.test")

    await connection.close()
    assert socket.closed

    socket.fail_with = OSError("already gone")
    await asyncio.wait_for(connection.close(), timeout=1)


@pytest.mark.live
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

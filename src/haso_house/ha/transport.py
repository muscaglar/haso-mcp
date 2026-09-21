"""JSON frames over a WebSocket: the connection port, and its adapter over `websockets`.

The link never sees the `websockets` library. It sees two small protocols, which the scripted
transport in `haso_house.ha.testing` also implements, and one error with one subclass. Whatever
the library raises is translated here, and the translation keeps only the CLASS NAME of what went
wrong: an address can carry credentials and a peer can say anything, so neither reaches a message.
Nothing here knows what Home Assistant says in a frame.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Mapping
from typing import Protocol, cast

from websockets.asyncio.client import connect as websockets_connect
from websockets.exceptions import ConnectionClosedOK, WebSocketException

from haso_house.domain.json_types import JsonObject
from haso_house.ports.ha_link import HouseError

MAX_FRAME_BYTES = 32 * 1024 * 1024
"""A full state dump of a large house is several megabytes; the library's default is one."""

KEEPALIVE_S = 20.0
"""A ping this often and this long to answer it: a peer that went silent is given up in 40 s."""

VENDOR_LOGGER = "haso_house.ha.websockets"
"""The logger handed to the library instead of its own, so that its level is ours to pin."""


class TransportError(HouseError):
    """The connection could not be made, or failed while it was in use."""


class PeerClosedError(TransportError):
    """The other side closed the connection in an orderly way (a restart, usually)."""


class WsConnection(Protocol):
    """One open connection that carries JSON objects both ways."""

    async def send(self, frame: JsonObject) -> None:
        """Send one frame.

        Raises:
            TransportError: The connection is gone.
        """
        ...

    async def receive(self) -> JsonObject:
        """Wait for the next frame. The implementation's keepalive bounds the wait on a dead peer.

        Raises:
            PeerClosedError: The peer closed the connection.
            TransportError: The connection failed, or the peer sent something that is not a
                JSON object.
        """
        ...

    async def close(self) -> None:
        """Close the connection. Never raises, and is safe on a connection already gone."""
        ...


class WsTransport(Protocol):
    """Opens connections. The link bounds every call in time; an implementation need not."""

    async def connect(self, url: str) -> WsConnection:
        """Open a connection to `url`.

        Raises:
            TransportError: Nothing answered, or what answered does not speak WebSocket.
        """
        ...


class _VendorSocket(Protocol):
    """The three methods of the library's connection this adapter uses."""

    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


class _VendorConnect(Protocol):
    """The library's `connect`, reduced to the options this adapter sets."""

    def __call__(
        self,
        uri: str,
        *,
        proxy: None,
        open_timeout: None,
        logger: logging.Logger,
        max_size: int,
        ping_interval: float,
        ping_timeout: float,
    ) -> Awaitable[_VendorSocket]: ...


class DirectConnect(websockets_connect):
    """The library's `connect`, which never follows a redirect.

    The link presents its credential to whoever answers, so the answer has to come from the
    address that was configured. A redirect of the opening handshake is a failed connection.
    """

    def process_redirect(self, exc: Exception) -> Exception | str:
        """Return `exc` itself, which the library reads as "not a redirect to follow"."""
        return exc


def quiet_vendor_logger() -> logging.Logger:
    """Return the logger the library gets, with everything below a warning switched off.

    At DEBUG the library logs the head and tail of every frame, both ways: the credential, entity
    ids, states and Home Assistant's free text. It decides that per connection from this logger,
    so the level is pinned again before every connection, whatever the root logger is set to.
    """
    logger = logging.getLogger(VENDOR_LOGGER)
    logger.setLevel(logging.WARNING)
    return logger


class WebsocketsTransport:
    """The production `WsTransport`, over the `websockets` library.

    The connection carries the server's one Home Assistant credential. So it never goes through
    a proxy taken from the environment, never follows a redirect, and the library never logs a
    frame. Opening has no timer of its own: the link bounds it, and one timer means one cause.
    Keepalive pings stay on: they turn a peer that silently went away into a `TransportError`,
    which is what ends the link's wait for the next frame.
    """

    def __init__(self, *, connector: _VendorConnect = DirectConnect) -> None:
        self._connector = connector

    async def connect(self, url: str) -> WsConnection:
        """Open a connection to `url`, directly."""
        try:
            socket = await self._connector(
                url,
                proxy=None,
                open_timeout=None,
                logger=quiet_vendor_logger(),
                max_size=MAX_FRAME_BYTES,
                ping_interval=KEEPALIVE_S,
                ping_timeout=KEEPALIVE_S,
            )
        except (OSError, WebSocketException) as error:
            raise TransportError(f"could not connect ({type(error).__name__})") from error
        return _WebsocketsConnection(socket)


class _WebsocketsConnection:
    """A `WsConnection` over one connection of the library."""

    def __init__(self, socket: _VendorSocket) -> None:
        self._socket = socket

    async def send(self, frame: JsonObject) -> None:
        try:
            await self._socket.send(json.dumps(frame, default=_as_builtin))
        except (OSError, WebSocketException) as error:
            raise TransportError(f"could not send ({type(error).__name__})") from error

    async def receive(self) -> JsonObject:
        try:
            message = await self._socket.recv()
        except ConnectionClosedOK as error:
            raise PeerClosedError("the peer closed the connection") from error
        except (OSError, WebSocketException) as error:
            raise TransportError(f"the connection failed ({type(error).__name__})") from error
        try:
            frame: object = json.loads(message)
        except ValueError as error:
            raise TransportError("the peer sent something that is not JSON") from error
        if not isinstance(frame, dict):
            raise TransportError("the peer sent JSON that is not an object")
        return cast("JsonObject", frame)

    async def close(self) -> None:
        try:
            await self._socket.close()
        except (OSError, WebSocketException):
            # Closing is the last thing done to a connection, often because it already failed.
            # There is nothing left to do about a failure to close, and nobody to tell.
            return


def _as_builtin(value: object) -> object:
    """Let `json` write the read-only mappings that frozen values hold (service data, mostly)."""
    if isinstance(value, Mapping):
        return dict(cast("Mapping[str, object]", value))
    raise TypeError(f"{type(value).__name__} cannot be written as JSON")

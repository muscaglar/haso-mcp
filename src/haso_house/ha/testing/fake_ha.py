"""A scripted Home Assistant, in memory: the `WsTransport` behind frame-level tests of the link.

`ScriptedTransport` plays Home Assistant's side of the conversation the way the real one does. It
asks for a credential first, accepts or refuses it, answers each numbered command from a script
(a result, an error frame, or silence), refuses a number that does not increase, pushes events
only to a connection that subscribed to them, and can drop the connection in the middle of a
call or right behind a reply. A test scripts it, runs the real link against it, and asserts on
`sent`.

It speaks Home Assistant's words, which is why it lives with the other test doubles: production
code cannot import it, and a meta-test keeps those words out of everything else.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.ha.transport import PeerClosedError, TransportError, WsConnection

type Answer = JsonValue | Callable[[JsonObject], JsonValue]
"""A scripted result: a value, or a function of the command frame that asked for it."""

ELM_TIME = "2026-03-02T08:00:00+00:00"
"""When pushed events say they fired, unless a test says otherwise."""


class ScriptedTransport:
    """The test double for `WsTransport`.

    Attributes:
        sent: Every frame the client sent, over every connection, in order.
        urls: The address of every connection attempt, in order.
    """

    def __init__(self, *, ha_version: str = "2026.8.1") -> None:
        self.sent: list[JsonObject] = []
        self.urls: list[str] = []
        self._ha_version = ha_version
        self._answers: dict[str, Answer] = {}
        self._errors: dict[str, JsonObject] = {}
        self._held: set[str] = set()
        self._last_words: set[str] = set()
        self._greeting: JsonObject = {"type": "auth_required", "ha_version": ha_version}
        self._verdict: JsonObject = {"type": "auth_ok", "ha_version": ha_version}
        self._refusals = 0
        self._hanging = False
        self._opened: list[_ScriptedConnection] = []

    @property
    def connections(self) -> int:
        """How many connection attempts were answered with a connection."""
        return len(self._opened)

    @property
    def open_connections(self) -> int:
        """How many connections the client has opened and not closed."""
        return sum(1 for connection in self._opened if not connection.closed)

    @property
    def _current(self) -> _ScriptedConnection | None:
        return self._opened[-1] if self._opened else None

    async def connect(self, url: str) -> WsConnection:
        """Open a scripted connection, or fail or hang if the script says so."""
        self.urls.append(url)
        if self._hanging:
            await asyncio.get_running_loop().create_future()
        if self._refusals > 0:
            self._refusals -= 1
            raise TransportError("the scripted transport refused the connection")
        connection = _ScriptedConnection(self._react)
        connection.deliver(self._greeting)
        self._opened.append(connection)
        return connection

    def sent_of(self, command: str) -> list[JsonObject]:
        """Return the frames of one command type, in the order they were sent."""
        return [frame for frame in self.sent if frame.get("type") == command]

    def answer(self, command: str, result: Answer) -> None:
        """Answer every `command` from now on with `result` (see `Answer`).

        Subscriptions need no script: they are confirmed, and remembered for `push_event`.
        """
        self._answers[command] = result
        self._errors.pop(command, None)
        self._held.discard(command)

    def fail(self, command: str, code: str, message: str = "free text nobody may repeat") -> None:
        """Answer every `command` from now on with an error frame."""
        self._errors[command] = {"code": code, "message": message}

    def hold(self, command: str) -> None:
        """Never answer `command`: how a test makes a timeout, or a drop in the middle of a call."""
        self._held.add(command)

    def close_after(self, command: str) -> None:
        """Close right behind the reply to `command`, in one read, as a restart can."""
        self._last_words.add(command)

    def reject_auth(self, message: str = "Invalid access token or password") -> None:
        """Refuse the credential from now on."""
        self._verdict = {"type": "auth_invalid", "message": message}

    def accept_auth(self) -> None:
        """Accept the credential again."""
        self._verdict = {"type": "auth_ok", "ha_version": self._ha_version}

    def script_handshake(
        self, *, greeting: JsonObject | None = None, verdict: JsonObject | None = None
    ) -> None:
        """Replace the first frame, or the reply to the credential, with something unexpected."""
        self._greeting = self._greeting if greeting is None else greeting
        self._verdict = self._verdict if verdict is None else verdict

    def refuse_connections(self, times: int) -> None:
        """Make the next `times` connection attempts fail."""
        self._refusals = times

    def hang_connections(self, hanging: bool = True) -> None:
        """Make connection attempts never complete, until told otherwise."""
        self._hanging = hanging

    def push_event(
        self,
        event_type: str,
        data: JsonObject,
        *,
        origin: str | None = "LOCAL",
        time_fired: str = ELM_TIME,
    ) -> bool:
        """Fire an event; False when the current connection never subscribed to its type."""
        connection = self._current
        subscription = None if connection is None else connection.subscriptions.get(event_type)
        if connection is None or subscription is None:
            return False
        event: dict[str, JsonValue] = {
            "event_type": event_type,
            "data": data,
            "time_fired": time_fired,
        }
        if origin is not None:
            event["origin"] = origin
        connection.deliver({"id": subscription, "type": "event", "event": event})
        return True

    def push_frame(self, frame: JsonObject) -> None:
        """Deliver a raw frame on the current connection, however malformed."""
        if self._current is not None:
            self._current.deliver(frame)

    def drop(self, *, clean: bool = True) -> None:
        """End the current connection: an orderly close by the peer, or a failure."""
        if self._current is not None:
            error = PeerClosedError if clean else TransportError
            self._current.end(error("the scripted connection dropped"))

    def _react(self, connection: _ScriptedConnection, frame: JsonObject) -> None:
        self.sent.append(frame)
        command, message_id = frame.get("type"), frame.get("id")
        if command == "auth":
            connection.authenticated = self._verdict.get("type") == "auth_ok"
            connection.deliver(self._verdict)
        elif not connection.authenticated or not isinstance(message_id, int):
            connection.end(PeerClosedError("Home Assistant hangs up on a client that skips auth"))
        elif not isinstance(command, str) or command in self._held:
            return
        elif message_id <= connection.last_id:
            reuse = {"code": "id_reuse", "message": "Identifier values have to increase."}
            connection.deliver({"id": message_id, **_error(reuse)})
        else:
            connection.last_id = message_id
            reply = self._reply(connection, command, frame, message_id)
            connection.deliver({"id": message_id, **reply})
            if command in self._last_words:
                connection.end(PeerClosedError("Home Assistant went away behind its reply"))

    def _reply(
        self, connection: _ScriptedConnection, command: str, frame: JsonObject, message_id: int
    ) -> JsonObject:
        if command in self._errors:
            return _error(self._errors[command])
        if command == "subscribe_events":
            connection.subscriptions[str(frame.get("event_type"))] = message_id
            return _result(None)
        if command not in self._answers:
            return _error({"code": "unknown_command", "message": "Unknown command."})
        answer = self._answers[command]
        return _result(answer(frame) if callable(answer) else answer)


class _ScriptedConnection:
    """One scripted connection: an inbox of frames, ended by an error."""

    def __init__(self, react: Callable[[_ScriptedConnection, JsonObject], None]) -> None:
        self.authenticated = False
        self.last_id = 0
        self.subscriptions: dict[str, int] = {}
        self.closed = False
        self._react = react
        self._inbox: asyncio.Queue[JsonObject | TransportError] = asyncio.Queue()
        self._gone = False
        self._ended: TransportError | None = None

    def deliver(self, frame: JsonObject) -> None:
        """Queue a frame for the client to receive."""
        self._inbox.put_nowait(frame)

    def end(self, error: TransportError) -> None:
        """End the connection: what is already queued is still received, then `error`."""
        self._gone = True
        self._inbox.put_nowait(error)

    async def send(self, frame: JsonObject) -> None:
        if self._gone or self.closed:
            raise TransportError("the scripted connection is gone")
        self._react(self, frame)

    async def receive(self) -> JsonObject:
        if self._ended is not None:
            raise self._ended
        item = await self._inbox.get()
        if isinstance(item, TransportError):
            self._ended = item
            raise item
        return item

    async def close(self) -> None:
        self.closed = True


def _result(result: JsonValue) -> JsonObject:
    return {"type": "result", "success": True, "result": result}


def _error(error: JsonObject) -> JsonObject:
    return {"type": "result", "success": False, "error": error}

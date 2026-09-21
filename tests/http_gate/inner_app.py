"""Stand-ins for everything behind the gate: small ASGI apps that remember what reached them.

`KeyedApp` answers the way the real stack does (the SDK's bearer check, the mounts' scope check),
so that a test of the gate sees honest 401 and 403 answers without any SDK code. `ScriptedApp`
answers whatever a test tells it to, or fails in the ways a real app can.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from starlette.types import Message, Receive, Scope, Send

from haso_house.domain.entry_points import Mount, serves
from haso_house.testing.static_clients import StaticClientDirectory

MOUNT_PATHS = {
    "/voice/mcp": Mount.VOICE,
    "/operator/mcp": Mount.OPERATOR,
    "/hooks/announce": Mount.HOOKS,
}


class ClientWentAwayError(Exception):
    """What a framework raises when the body it was reading ends in a disconnect."""


async def answer(send: Send, status: int, text: bytes = b"") -> None:
    """Send one complete response."""
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": text})


@dataclass
class ReadBody:
    """What an app got to see of a request body."""

    data: bytes = b""
    disconnected: bool = False


async def read_body(receive: Receive) -> ReadBody:
    """Read the request body the way a framework does: until it ends, or the client goes away."""
    seen = ReadBody()
    while True:
        message: Message = await receive()
        if message["type"] == "http.disconnect":
            seen.disconnected = True
            return seen
        seen.data += message.get("body", b"")
        if not message.get("more_body", False):
            return seen


@dataclass
class ScriptedApp:
    """An app that reads the body and then does what the test scripted.

    Attributes:
        status: The status it answers with.
        error: Raised instead of answering, when set.
        error_after_answer: Raised after the answer was sent, when set.
        silent: Return without answering at all.
        on_disconnect: What a body that ends in a disconnect leads to: `crash` tries to answer
            500 and then raises, as a framework's error middleware does; `return` just returns.
        scopes: Every scope that reached the app.
        bodies: What it saw of each request body.
    """

    status: int = 200
    error: Exception | None = None
    error_after_answer: Exception | None = None
    silent: bool = False
    on_disconnect: str = "crash"
    scopes: list[Scope] = field(default_factory=list[Scope])
    bodies: list[ReadBody] = field(default_factory=list[ReadBody])

    @property
    def calls(self) -> int:
        """How many connections reached the app."""
        return len(self.scopes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.scopes.append(scope)
        if scope["type"] != "http":
            return
        body = await read_body(receive)
        self.bodies.append(body)
        if body.disconnected:
            if self.on_disconnect == "crash":
                await answer(send, 500)
                raise ClientWentAwayError
            return
        if self.error is not None:
            raise self.error
        if not self.silent:
            await answer(send, self.status)
        if self.error_after_answer is not None:
            raise self.error_after_answer


class KeyedApp(ScriptedApp):
    """An app that checks the bearer key the way the mounts behind the gate do.

    No usable key is 401. A valid key of a suspended client, or of a kind the mount does not
    serve, is 403. Paths outside the mounts (`/healthz`) are served to anybody.
    """

    def __init__(self, directory: StaticClientDirectory) -> None:
        super().__init__()
        self._directory = directory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.status = self._status_for(scope)
        await super().__call__(scope, receive, send)

    def _status_for(self, scope: Scope) -> int:
        mount = MOUNT_PATHS.get(scope["path"])
        if mount is None:
            return 200
        headers = dict(scope["headers"])
        credentials = headers.get(b"authorization", b"").decode("latin-1")
        if not credentials.lower().startswith("bearer "):
            return 401
        client = self._directory.authenticate(credentials[7:]).principal
        if client is None:
            return 401
        return 403 if client.suspended or not serves(mount, client.kind) else 200


class AnswersBeforeReadingApp(ScriptedApp):
    """An app that starts its response first and only then reads the request body."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        self.scopes.append(scope)
        body = await read_body(receive)
        self.bodies.append(body)
        if body.disconnected:
            raise ClientWentAwayError
        await send({"type": "http.response.body", "body": b""})

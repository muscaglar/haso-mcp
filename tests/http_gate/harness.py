"""What the gate tests share: ways in without a socket, stand-ins behind the gate, a troubled sink.

`browser` is for tests that read like HTTP. `drive` builds the ASGI scope and the body messages
by hand, for what an HTTP client would refuse to send: a header name in capitals, two `Host`
headers, a `Content-Length` that lies. `KeyedApp` answers the way the real stack does (the SDK's
bearer check, the mounts' scope check), so that a test of the gate sees honest 401 and 403
answers without any SDK code; `ScriptedApp` answers whatever a test tells it to, or fails in
the ways a real app can. `TroubledSink` is an audit sink in the kinds of trouble a disk gets into.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta

import httpx2
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from haso_house.domain import AuditRecord, ClientsDocument, Mount, serves
from haso_house.ports import LogEvent
from haso_house.testing import (
    AUTOMATIONS_KEY,
    ELM_EPOCH,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    RecordingTelemetry,
    StaticClientDirectory,
    automation_client,
    client_entry,
    clients_document,
    kitchen_node,
    operator_client,
    voice_client,
)
from haso_mcp.gate import GateSettings

HOST = "127.0.0.1:8765"
HOST_HEADER = (b"host", HOST.encode())
KEY_HEADER = (b"authorization", f"Bearer {KITCHEN_NODE_KEY}".encode())
LOCAL_PEER = "127.0.0.1"
OTHER_PEER = "192.0.2.10"
UNKNOWN_KEY = "elm-nobody-has-this-test-key"
SETTINGS = GateSettings(allowed_hosts=("127.0.0.1:*", "localhost:*"))


def gate_clients() -> ClientsDocument:
    """Elm Cottage's clients as the gate tests need them.

    The kitchen node is in good standing, the retired node's key EXPIRED yesterday, the lounge
    node is suspended, and there is one operator and one automation.
    """
    yesterday = ELM_EPOCH - timedelta(days=1)
    return clients_document(
        client_entry(kitchen_node(), KITCHEN_NODE_KEY),
        client_entry(
            voice_client("retired-node", area="study"), RETIRED_NODE_KEY, not_after=yesterday
        ),
        client_entry(voice_client("lounge-node", area="lounge", suspended=True), LOUNGE_NODE_KEY),
        client_entry(operator_client("laptop"), LAPTOP_KEY),
        client_entry(automation_client("house-automations"), AUTOMATIONS_KEY),
    )


def refusals(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    """The (mount, rule) of every `http.gate.refused` line, in order."""
    events = telemetry.events_named(LogEvent.HTTP_GATE_REFUSED)
    return [(event.fields["mount"], event.fields["rule"]) for event in events]


def bearer(key: str) -> dict[str, str]:
    """The header a client presents its key in."""
    return {"Authorization": f"Bearer {key}"}


def browser(gate: ASGIApp, peer: str = LOCAL_PEER) -> httpx2.AsyncClient:
    """An HTTP client whose requests arrive at `gate` from the address `peer`."""
    transport = httpx2.ASGITransport(app=gate, client=(peer, 50000))
    return httpx2.AsyncClient(transport=transport, base_url=f"http://{HOST}")


@dataclass
class Answer:
    """What came back from a hand-driven request."""

    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict[str, str])
    body: bytes = b""
    messages: list[Message] = field(default_factory=list[Message])


def http_scope(
    path: str, headers: Iterable[tuple[bytes, bytes]], peer: str | None, method: str = "POST"
) -> Scope:
    """Build the scope a server would hand over for one HTTP request."""
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": list(headers),
        "client": None if peer is None else (peer, 50000),
        "server": ("127.0.0.1", 8765),
    }


async def drive(
    gate: ASGIApp,
    path: str = "/voice/mcp",
    *,
    headers: Sequence[tuple[bytes, bytes]] = ((b"host", HOST.encode()),),
    chunks: Sequence[bytes] = (b"",),
    peer: str | None = LOCAL_PEER,
) -> Answer:
    """Send one hand-built request through `gate`; the body arrives as `chunks`."""
    pending = list(chunks)
    result = Answer()

    async def receive() -> Message:
        if not pending:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": pending.pop(0), "more_body": bool(pending)}

    async def send(message: Message) -> None:
        result.messages.append(message)
        if message["type"] == "http.response.start":
            result.status = message["status"]
            result.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            result.body += message.get("body", b"")

    await gate(http_scope(path, headers, peer), receive, send)
    return result


MOUNT_PATHS = {
    "/voice/mcp": Mount.VOICE,
    "/operator/mcp": Mount.OPERATOR,
    "/household/mcp": Mount.HOUSEHOLD,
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


class TroubledSink:
    """An `AuditSink` that writes to a list until a test stalls or breaks it.

    Attributes:
        records: Everything that reached the trail, oldest first.
        stalled: While True, a write never finishes, as on a disk that hangs.
        error: While set, a write raises it.
        started: How many writes were attempted.
        cancelled: How many of them were cancelled while they hung.
    """

    def __init__(self) -> None:
        self.records: list[AuditRecord] = []
        self.stalled = False
        self.error: Exception | None = None
        self.started = 0
        self.cancelled = 0

    @property
    def counts(self) -> list[int | None]:
        """The `count` of every record on the trail, oldest first."""
        return [record.count for record in self.records]

    async def record(self, record: AuditRecord) -> None:
        self.started += 1
        if self.error is not None:
            raise self.error
        if self.stalled:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        self.records.append(record)

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        return tuple(self.records[-limit:]) if limit > 0 else ()

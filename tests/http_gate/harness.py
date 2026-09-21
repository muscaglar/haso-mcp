"""Ways to talk to the gate without a socket: an HTTP client over ASGI, and hand-built scopes.

`browser` is for tests that read like HTTP. `drive` builds the ASGI scope and the body messages
by hand, for what an HTTP client would refuse to send: a header name in capitals, two `Host`
headers, a `Content-Length` that lies.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta

import httpx2
from starlette.types import ASGIApp, Message, Scope

from haso_house.domain.client_keys import ClientsDocument
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import (
    automation_client,
    client_entry,
    clients_document,
    operator_client,
    voice_client,
)
from haso_house.testing.elm_cottage import (
    AUTOMATIONS_KEY,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    kitchen_node,
)
from haso_house.testing.fake_clock import ELM_EPOCH
from haso_house.testing.recording_telemetry import RecordingTelemetry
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

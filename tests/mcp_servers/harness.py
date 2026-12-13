"""The three servers over stub use cases, reached the way a real client reaches them.

Nothing here binds a socket. `httpx2.ASGITransport` hands each request to the SDK's own Starlette
app, so the bearer backend, the scope check, the state boundary and the handlers all run as they
do in production, with the published test keys of Elm Cottage. `ASGITransport` buffers a whole
response, so a listen stream is driven through `Mounts.stream` (the same app, frame by frame) or
through the in-process client, which skips authentication and is given an identity by `as_client`.

A `Client` is opened in the test body (`async with mounts.connect(...)`), never in a fixture.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from collections.abc import AsyncGenerator, Generator, Mapping, Sequence
from typing import Any, cast

import httpx2
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server, ServerRequestContext
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl, BaseModel
from starlette.applications import Starlette
from starlette.types import Message

from haso_house.domain import (
    TURN_META_KEY,
    ClientsDocument,
    EntryPoint,
    Mount,
    Routine,
    Scope,
)
from haso_house.ports import ClientDirectory
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    FakeClock,
    RecordingCallGuard,
    RecordingTelemetry,
    SequentialIdSource,
    StaticClientDirectory,
    client_entry,
    clients_document,
    elm_clients,
    elm_policy,
    kitchen_node,
)
from haso_mcp.auth import MOUNT_SCOPE, StaticKeyVerifier
from haso_mcp.household_server import HouseholdServices, build_household_server
from haso_mcp.operator_server import OperatorServices, build_operator_server
from haso_mcp.voice_server import BusOutboxCue, VoiceServices, build_voice_server
from tests.mcp_servers.stubs import (
    Script,
    StubAgenda,
    StubControl,
    StubExplain,
    StubFastPath,
    StubLocation,
    StubNode,
    StubNotes,
    StubOperator,
    StubPhones,
    StubReads,
    StubScenes,
    StubSpeech,
    StubTodo,
    StubWeather,
)

BASE_URL = "http://127.0.0.1:8765"
MCP_URL = f"{BASE_URL}/mcp"
MODERN = "2026-07-28"
STATE_KEY = "elm-cottage-state-sealing-test-key-0001"
ELM_ROUTINES = elm_policy().routines
"""The routines of Elm Cottage's policy.yaml, which every voice server here declares by default."""
OUTBOX_URI = "house://outbox/elm-kitchen-outbox-token"
NARROW_KEY = "elm-narrow-node-test-key"
KEY_OF: Mapping[Mount, str] = {
    Mount.VOICE: KITCHEN_NODE_KEY,
    Mount.OPERATOR: LAPTOP_KEY,
    Mount.HOUSEHOLD: KITCHEN_NODE_KEY,
}
"""A key that opens each mount. What holds on every mount is parametrised over this."""

WAIT_S = 5.0
"""A bound on every wait for a stream, so that a lost frame fails a test instead of hanging it."""

CLEAN_TURN: Mapping[str, Any] = {
    "session_id": "kitchen-node-s1",
    "wake_word": True,
    "tainted": False,
    "sources": [],
    "transcript": "turn on the kitchen ceiling light",
}
"""The turn claims of an untainted turn that began with a wake word."""

LIGHT_ON: dict[str, Any] = {
    "action": "turn_on",
    "targets": {"entity_ids": ["light.kitchen_ceiling"]},
    "idempotency_key": "turn-7",
}
"""A valid `act` call."""

VALID: Mapping[EntryPoint, dict[str, Any]] = {
    EntryPoint.HANDLE_UTTERANCE: {"text": "turn on the lights", "idempotency_key": "turn-7"},
    EntryPoint.ACT: LIGHT_ON,
    EntryPoint.RUN_ROUTINE: {"routine": "goodnight", "idempotency_key": "turn-8"},
    EntryPoint.UNDO: {"idempotency_key": "turn-9"},
    EntryPoint.RUN_SCENE: {"scene": "date night", "idempotency_key": "turn-10"},
    EntryPoint.SAVE_SCENE: {"name": "date night"},
    EntryPoint.FIND: {"query": "ceiling", "limit": 3},
    EntryPoint.QUERY: {"kind": "state", "entity_ids": ["light.kitchen_ceiling"]},
    EntryPoint.WEATHER: {"when": "today"},
    EntryPoint.LOCATION: {},
    EntryPoint.NODE_HELLO: {
        "manifest": {"name": "voice-node", "version": "0.1.0", "contract_min": 1, "contract_max": 1}
    },
    EntryPoint.OUTBOX_ACK: {"id": "ob-7f3a", "result": "spoken"},
    EntryPoint.REGISTRY_LIST: {"kind": "entities"},
    EntryPoint.ENTITY_GET: {"entity_id": "light.kitchen_ceiling"},
    EntryPoint.HISTORY: {"entity_ids": ["light.kitchen_ceiling"]},
    EntryPoint.LOGBOOK: {"entity_ids": ["light.kitchen_ceiling"]},
    EntryPoint.SYSTEM_LOG: {"limit": 5},
    EntryPoint.AUDIT_TAIL: {},
    EntryPoint.POLICY_EXPLAIN: {"client": "kitchen-node", "utterance": "open the blind"},
    EntryPoint.AGENDA: {"range": "tomorrow"},
    EntryPoint.NOTES_SEARCH: {"query": "boiler"},
    EntryPoint.NOTES_READ: {"note_id": "house/boiler.md"},
    EntryPoint.NOTES_APPEND: {"text": "buy oat milk"},
    EntryPoint.TODO_LIST: {},
    EntryPoint.TODO_ADD: {"item": "oat milk"},
    EntryPoint.TODO_DONE: {"item": "oat milk", "list": "shopping"},
    EntryPoint.SEND_TO_PHONE: {"person": "alice", "text": "Dinner is at seven."},
    EntryPoint.SAY_IN_ROOM: {"room": "Kitchen", "text": "Dinner is ready"},
}
"""One valid call of every tool of every mount."""


def narrow_house(*scopes: Scope) -> ClientsDocument:
    """Elm Cottage with ONE client: the kitchen node, whose `NARROW_KEY` opens only `scopes`."""
    narrow = dataclasses.replace(kitchen_node(), scopes=frozenset(scopes))
    return clients_document(client_entry(narrow, NARROW_KEY))


def turn_meta(**changes: Any) -> types.RequestParamsMeta:
    """Request `_meta` carrying the clean turn, with the given claims changed."""
    return as_meta({TURN_META_KEY: {**CLEAN_TURN, **changes}})


def as_meta(meta: Mapping[str, Any]) -> types.RequestParamsMeta:
    """Any JSON object as request `_meta`, which is an open map on the wire."""
    return cast("types.RequestParamsMeta", dict(meta))


class Stream:
    """One HTTP response of a mount as it arrives: its status, then its server-sent messages."""

    def __init__(self, sent: asyncio.Queue[Message]) -> None:
        self._sent = sent
        self._text = ""

    async def status(self) -> int:
        """The HTTP status: the first thing an ASGI app sends."""
        start = await asyncio.wait_for(self._sent.get(), WAIT_S)
        assert start["type"] == "http.response.start"
        return int(start["status"])

    async def body(self) -> dict[str, Any]:
        """The JSON body of a response that turned out not to be a stream."""
        chunk = await asyncio.wait_for(self._sent.get(), WAIT_S)
        return json.loads(chunk["body"])

    async def message(self) -> dict[str, Any]:
        """The next JSON-RPC message of the event stream; an event without data is skipped."""
        while True:
            event, complete, rest = self._text.partition("\r\n\r\n")
            if not complete:
                chunk = await asyncio.wait_for(self._sent.get(), WAIT_S)
                self._text += chunk.get("body", b"").decode()
                continue
            self._text = rest
            data = "".join(line[5:] for line in event.splitlines() if line.startswith("data:"))
            if data.strip():
                return json.loads(data)


class Mounts:
    """All three servers, fresh, over one script of stub use cases and the shared test doubles.

    Attributes:
        script: What the stub use cases answer, and everything they were asked.
        guard: The recording call guard every server was given.
        telemetry: The strict recording telemetry every server was given.
        directory: Who the clients are; Elm Cottage unless a test brings its own.
        cue: The outbox cue whose listen streams the voice server serves.
    """

    def __init__(
        self,
        *,
        document: ClientsDocument | None = None,
        directory: ClientDirectory | None = None,
        calendar: bool = True,
        notes: bool = True,
        todo: bool = True,
        phones: bool = True,
        people: Sequence[str] = (),
        routines: Sequence[Routine] = ELM_ROUTINES,
        weather: bool = True,
        location: bool = True,
        reads_taint: bool = True,
        scenes: bool = True,
        speech: bool = True,
        rooms: Sequence[str] = (),
    ) -> None:
        """`calendar`, `notes`, `todo` and `phones` say which sources household.yaml configures,
        `people` the names its `phones` list and `reads_taint` what it says of reads; `routines`
        what policy.yaml declares, `weather` whether it names a weather entity, `location`
        whether it has the `location` key, `scenes` whether it keeps agent scenes. `speech` and
        `rooms` are household.yaml's `speech` section; with no rooms `say_in_room` is described
        as the catalogue has it."""
        self.clock = FakeClock()
        self.telemetry = RecordingTelemetry()
        self.guard = RecordingCallGuard()
        self.ids = SequentialIdSource("request")
        self.script = Script()
        self.cue = BusOutboxCue()
        self.directory: ClientDirectory = directory or StaticClientDirectory(
            document or elm_clients(), self.clock
        )
        script, guard = self.script, self.guard
        voice = VoiceServices(
            control=StubControl(script),
            fast_path=StubFastPath(script),
            reads=StubReads(script),
            node=StubNode(script),
            guard=guard,
            clients=self.directory,
            weather=StubWeather(script) if weather else None,
            location=StubLocation(script) if location else None,
            scenes=StubScenes(script) if scenes else None,
        )
        operator = OperatorServices(
            StubOperator(script), StubExplain(script), guard, self.directory
        )
        self.voice = build_voice_server(
            voice,
            self.clock,
            self.ids,
            self.telemetry,
            state_keys=[STATE_KEY],
            cue=self.cue,
            routines=routines,
        )
        self.operator = build_operator_server(operator, self.clock, self.ids, self.telemetry)
        household = HouseholdServices(
            agenda=StubAgenda(script) if calendar else None,
            notes=StubNotes(script) if notes else None,
            todo=StubTodo(script) if todo else None,
            phones=StubPhones(script) if phones else None,
            speech=StubSpeech(script, tuple(rooms)) if speech else None,
            guard=guard,
            clients=self.directory,
        )
        self.household = build_household_server(
            household,
            self.clock,
            self.ids,
            self.telemetry,
            reads_taint=reads_taint,
            people=people,
        )

    def server(self, mount: Mount) -> Server[Any]:
        servers = {Mount.VOICE: self.voice, Mount.OPERATOR: self.operator}
        return servers.get(mount, self.household)

    def app(self, mount: Mount) -> Starlette:
        """The mount's ASGI app, wired as the composition root wires it: one required scope."""
        return self.server(mount).streamable_http_app(
            stateless_http=True,
            json_response=False,
            token_verifier=StaticKeyVerifier(self.directory, mount),
            auth=AuthSettings(
                issuer_url=AnyHttpUrl("https://haso.invalid"),
                resource_server_url=None,
                required_scopes=[MOUNT_SCOPE[mount]],
            ),
        )

    @contextlib.asynccontextmanager
    async def http(self, mount: Mount, key: str | None) -> AsyncGenerator[httpx2.AsyncClient]:
        """A plain HTTP client of the mount, presenting `key` as its bearer key."""
        app = self.app(mount)
        headers = {} if key is None else {"Authorization": f"Bearer {key}"}
        transport = httpx2.ASGITransport(app=app)
        async with (
            self.server(mount).session_manager.run(),
            httpx2.AsyncClient(transport=transport, base_url=BASE_URL, headers=headers) as http,
        ):
            yield http

    @contextlib.asynccontextmanager
    async def stream(
        self, mount: Mount, key: str, method: str, params: dict[str, Any], request_id: int | str = 1
    ) -> AsyncGenerator[Stream]:
        """One request whose response is read frame by frame; leaving the block hangs up."""
        sent: asyncio.Queue[Message] = asyncio.Queue()
        hung_up = asyncio.Event()
        rpc = json.dumps(rpc_body(method, params, request_id)).encode()
        body = [{"type": "http.request", "body": rpc}]

        async def receive() -> Message:
            if body:
                return body.pop()
            await hung_up.wait()
            return {"type": "http.disconnect"}

        headers = {**rpc_headers(method, params), "Authorization": f"Bearer {key}"}
        headers |= {"Host": "127.0.0.1:8765", "Content-Type": "application/json"}
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8765),
        }
        app = self.app(mount)
        async with self.server(mount).session_manager.run():
            serving = asyncio.ensure_future(app(scope, receive, sent.put))
            try:
                yield Stream(sent)
            finally:
                hung_up.set()
                await asyncio.wait_for(serving, WAIT_S)

    @contextlib.asynccontextmanager
    async def connect(
        self, mount: Mount, key: str, *, legacy: bool = False
    ) -> AsyncGenerator[Client]:
        """An SDK client of the mount, authenticated with `key`; `legacy` forces a handshake."""
        mode = "legacy" if legacy else "auto"
        async with (
            self.http(mount, key) as http,
            Client(streamable_http_client(MCP_URL, http_client=http), mode=mode) as client,
        ):
            yield client


def rpc_body(method: str, params: dict[str, Any], request_id: int | str = 1) -> dict[str, Any]:
    """One modern-era JSON-RPC request, with the `_meta` the protocol asks of every request."""
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
        **params.get("_meta", {}),
    }
    body = {"jsonrpc": "2.0", "id": request_id, "method": method}
    return {**body, "params": {**params, "_meta": meta}}


def rpc_headers(method: str, params: dict[str, Any]) -> dict[str, str]:
    """The HTTP headers the SDK checks against the body of such a request."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
    }
    named = params.get("name", params.get("uri"))
    if named is not None:
        headers["Mcp-Name"] = str(named)
    return headers


async def post(
    http: httpx2.AsyncClient, method: str, params: dict[str, Any], request_id: int | str = 1
) -> httpx2.Response:
    """One raw modern-era JSON-RPC request, for looking at HTTP statuses and wire results."""
    body = rpc_body(method, params, request_id)
    return await http.post("/mcp", json=body, headers=rpc_headers(method, params))


def request_context(
    method: str, params: Mapping[str, Any] | None = None
) -> ServerRequestContext[Any, Any]:
    """The context the SDK hands a handler or a middleware for one modern-era request."""
    return ServerRequestContext(
        session=cast("Any", None),
        lifespan_context={},
        protocol_version=MODERN,
        method=method,
        params=params,
    )


async def handle(server: Server[Any], method: str, params: BaseModel) -> Any:
    """Call a server's registered handler directly: no transport, no middleware, no seal.

    For what a transport cannot show: a handler's own return value, and cancellation. Wrap it
    in `as_client` to give the call an identity.
    """
    entry = server.get_request_handler(method)
    assert entry is not None
    return await entry.handler(request_context(method), params)


@contextlib.contextmanager
def as_client(client_id: str) -> Generator[None]:
    """Run an in-process call as a request the SDK had authenticated for this client."""
    token = AccessToken(token="withheld", client_id=client_id, scopes=[])
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        yield
    finally:
        auth_context_var.reset(reset)

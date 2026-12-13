"""Elm Cottage behind the REAL server, reached the way a client reaches it, with no socket.

Everything inside the container is production code. Only the outside world is a double: Home
Assistant (`FakeHaLink` over the in-memory house), the clock, the ids, telemetry, the audit sink,
the outbox store, the key source and the policy document. Requests go through
`httpx2.ASGITransport`, so the gate, the bearer check, the SDK's state seal and the use cases all
run as they do in production, on virtual time.

A scenario pokes the doubles on `Cottage` (press a button, set a text helper with `say`, move the
clock, edit the clients) and talks to the app with `call` and `read`. `ASGITransport` buffers a
whole response, so a long-poll is started with `begin` and awaited once virtual time has moved
(`retry_while_pressing` does both around a button press).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx2
from starlette.types import ASGIApp, Message

from haso_house.domain import (
    ENVELOPE_META_KEY,
    TURN_META_KEY,
    AuditKind,
    AuditRecord,
    ClientEntry,
    ClientId,
    ClientsDocument,
    EntityId,
    PolicyDocument,
    ReasonCode,
)
from haso_house.household import Mailbox
from haso_house.testing import (
    Elm,
    FakeClock,
    FakeHaLink,
    FakeHouse,
    InMemoryAuditSink,
    InMemoryKeySource,
    InMemoryOutboxStore,
    InMemorySceneStore,
    RecordingTelemetry,
    SequentialIdSource,
    clients_document,
    elm_clients,
    elm_cottage,
    elm_policy,
)
from haso_mcp.app.container import Container, Overrides
from haso_mcp.config import Settings

BASE_URL = "http://127.0.0.1:8765"
MODERN = "2026-07-28"
VOICE = "/voice/mcp"
OPERATOR = "/operator/mcp"

WAIT_S = 5.0
"""A REAL-time bound on every wait, so a scenario that is stuck fails instead of hanging."""

SETTLED_S = 30.0
"""Virtual seconds a cottage has already lived when a scenario begins: a confirm button counts
only once it has rested in `off` for ten."""

_TURNS_TO_QUEUE = 8
"""Settles the announcement pull needs to queue, cue and record one sentence for two nodes."""

LONG_POLL_S = 10.0
"""How long the server holds one retry of a WITNESS round (docs/CONTRACTS.md section 5)."""

HELLO: dict[str, Any] = {
    "manifest": {"name": "voice-node", "version": "0.1.0", "contract_min": 1, "contract_max": 1}
}

IN_A_TURN = frozenset(
    {
        "act", "run_routine", "undo", "handle_utterance", "find", "query", "weather", "location",
        "run_scene", "save_scene",
    }
)  # fmt: skip
"""The tools a node calls inside a turn. Only these carry turn claims: a hello, an acknowledgement,
a resource read and `tools/list` are made by the node's harness and carry none."""


def turn(session: str = "kitchen-s1", **changed: Any) -> dict[str, Any]:
    """The claims of an untainted turn that began with a wake word, with `changed` applied."""
    clean: dict[str, Any] = {
        "session_id": session,
        "wake_word": True,
        "tainted": False,
        "sources": [],
        "transcript": "",
    }
    return clean | changed


def act(action: str, key: str = "turn-1", value: Any = None, **targets: Any) -> dict[str, Any]:
    """The arguments of one `act` call; `ids=[...]` is short for `entity_ids`."""
    if "ids" in targets:
        targets["entity_ids"] = [str(entity_id) for entity_id in targets.pop("ids")]
    arguments: dict[str, Any] = {"action": action, "targets": targets, "idempotency_key": key}
    return arguments if value is None else arguments | {"value": value}


def edited_clients(
    client_id: str, entry: ClientEntry | None = None, *, serial: int = 4
) -> ClientsDocument:
    """Elm Cottage's clients.yaml with one client's entry replaced, or deleted when None."""
    kept = [e for e in elm_clients().entries if e.client.client_id != ClientId(client_id)]
    return clients_document(*kept, *([] if entry is None else [entry]), serial=serial)


@dataclass(frozen=True, slots=True)
class Answer:
    """One HTTP response of a mount: its status, its exact body and the JSON-RPC message in it."""

    http_status: int
    body: bytes
    message: dict[str, Any]

    @property
    def result(self) -> dict[str, Any]:
        """The JSON-RPC result; empty for an error or a bare HTTP refusal."""
        return self.message.get("result", {})

    @property
    def error_code(self) -> int | None:
        """The JSON-RPC error code, or None when the call was answered with a result."""
        return self.message.get("error", {}).get("code")

    @property
    def state(self) -> str | None:
        """The sealed `requestState` of a confirmation round; None for a final answer."""
        return self.result.get("requestState")

    @property
    def envelope(self) -> dict[str, Any]:
        """The ToolEnvelope: the structured content, or the `_meta` envelope of a round."""
        if self.state is not None:
            return self.result["_meta"][ENVELOPE_META_KEY]
        return self.result.get("structuredContent", {})

    @property
    def outcome(self) -> tuple[str | None, str | None]:
        """`(status, reason)` of the envelope: what a client switches on."""
        return self.envelope.get("status"), self.envelope.get("reason")

    @property
    def detail(self) -> dict[str, Any]:
        """The envelope's `detail`; empty when it has none."""
        return self.envelope.get("detail", {})


@dataclass(slots=True)
class Cottage:
    """The running server over Elm Cottage, with the doubles a scenario pokes and reads."""

    keys: InMemoryKeySource = field(default_factory=lambda: InMemoryKeySource(elm_clients()))
    clock: FakeClock = field(default_factory=FakeClock)
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    audit: InMemoryAuditSink = field(default_factory=InMemoryAuditSink)
    household_file: Path | None = None
    mailbox: Mailbox | None = None
    outbox_store: InMemoryOutboxStore = field(default_factory=InMemoryOutboxStore)
    scene_store: InMemorySceneStore = field(default_factory=InMemorySceneStore)
    """What stands for the agent scenes file: a test edits it as `haso-mcp scenes delete` does."""
    outlived: FakeHouse | None = None
    """The house a server that is started AGAIN finds: `restarted` hands it over."""
    policy: PolicyDocument = field(default_factory=elm_policy)
    house: FakeHouse = field(init=False)
    link: FakeHaLink = field(init=False)
    app: ASGIApp = field(init=False)

    def __post_init__(self) -> None:
        self.house = self.outlived or elm_cottage(self.clock)
        self.link = FakeHaLink(self.house, self.clock)
        overrides = Overrides(
            ha_link=self.link,
            clock=self.clock,
            ids=SequentialIdSource(),
            telemetry=self.telemetry,
            audit=self.audit,
            outbox_store=self.outbox_store,
            key_source=self.keys,
            policy=self.policy,
            mailbox=self.mailbox,
            scene_store=self.scene_store,
        )
        self.app = Container(_settings(self.household_file), overrides).app

    # ------------------------------------------------------------------ what a client does

    async def call(
        self,
        key: str | None,
        tool: str,
        arguments: dict[str, Any],
        *,
        claims: dict[str, Any] | None = None,
        state: str | None = None,
        confirm: bool | None = None,
        mount: str = VOICE,
    ) -> Answer:
        """One `tools/call`. `state` and `confirm` make it the retry of a confirmation round.

        A tool of `IN_A_TURN` carries `claims` (a clean turn unless given); any other tool
        carries claims only when the scenario gives some. `rpc` sends a call with no claim at all.
        """
        params: dict[str, Any] = {"name": tool, "arguments": arguments}
        if state is not None:
            params["requestState"] = state
        if confirm is not None:
            reply = {"action": "accept", "content": {"confirm": True}}
            params["inputResponses"] = {"confirm": reply if confirm else {"action": "decline"}}
        if claims is None and tool in IN_A_TURN:
            claims = turn()
        meta = None if claims is None else {TURN_META_KEY: claims}
        return await self.rpc(key, "tools/call", params, meta=meta, mount=mount)

    async def read(self, key: str, uri: str) -> Answer:
        """One `resources/read`, which carries no turn claim."""
        return await self.rpc(key, "resources/read", {"uri": uri})

    async def rpc(
        self,
        key: str | None,
        method: str,
        params: dict[str, Any],
        *,
        meta: dict[str, Any] | None = None,
        mount: str = VOICE,
    ) -> Answer:
        """One modern-era JSON-RPC request, always with id 1 so that bodies can be compared."""
        protocol: dict[str, Any] = {
            "io.modelcontextprotocol/protocolVersion": MODERN,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params | {"_meta": protocol | (meta or {})},
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MODERN,
            "Mcp-Method": method,
        }
        named = params.get("name", params.get("uri"))
        if named is not None:
            headers["Mcp-Name"] = str(named)
        async with self.http(key) as http:
            response = await http.post(mount, json=body, headers=headers)
        return Answer(response.status_code, response.content, _message_of(response))

    async def outbox_items(self, key: str) -> list[dict[str, Any]]:
        """Say hello and read the node's own outbox, as its harness does every 30 seconds."""
        read = await self.read(key, await self.outbox_uri(key))
        return json.loads(read.result["contents"][0]["text"])["items"]

    def begin(self, request: Coroutine[Any, Any, Answer]) -> asyncio.Task[Answer]:
        """Start a request that will wait on virtual time (a witness long-poll)."""
        return asyncio.ensure_future(request)

    def http(self, key: str | None) -> httpx2.AsyncClient:
        """A plain HTTP client of the app, presenting `key` as its bearer key."""
        headers = {} if key is None else {"Authorization": f"Bearer {key}"}
        transport = httpx2.ASGITransport(app=self.app)
        return httpx2.AsyncClient(transport=transport, base_url=BASE_URL, headers=headers)

    async def outbox_uri(self, key: str) -> str:
        """Say hello as a node does, and return the outbox URI the server answered with."""
        hello = await self.call(key, "node_hello", HELLO)
        assert hello.outcome == ("ok", None), hello.message
        return hello.detail["outbox_uri"]

    # ------------------------------------------------------------------ what happens around it

    async def say(self, text: str, helper: EntityId = Elm.house_notice) -> None:
        """Set a text helper as a Home Assistant automation does, and let the server take it in."""
        self.house.set_state(helper, text)
        for _ in range(_TURNS_TO_QUEUE):
            await self.clock.settle()

    async def press(self, button: EntityId, **how: Any) -> None:
        """Press a confirm button one virtual second from now, and let the server notice."""
        await self.clock.advance(1.0)
        self.house.press(button, **how)
        await self.clock.settle()

    async def retry_while_pressing(
        self,
        key: str,
        arguments: dict[str, Any],
        state: str | None,
        button: EntityId,
        *,
        tool: str = "act",
        claims: dict[str, Any] | None = None,
        **how: Any,
    ) -> Answer:
        """Retry a WITNESS round, press `button` while the server holds it, and take the answer."""
        waiting = self.begin(self.call(key, tool, arguments, claims=claims, state=state))
        await self.clock.settle()
        await self.press(button, **how)
        return await self.finish(waiting, after_s=LONG_POLL_S)

    async def finish(self, waiting: asyncio.Task[Answer], *, after_s: float = 0.0) -> Answer:
        """Let `after_s` virtual seconds pass, then take the answer of a request begun earlier."""
        await self.clock.advance(after_s)
        return await asyncio.wait_for(waiting, WAIT_S)

    async def edit_clients(self, document: ClientsDocument) -> None:
        """Edit clients.yaml and let the 5-second poll pick the change up."""
        self.keys.replace(document)
        await self.clock.advance(5.0)

    # ------------------------------------------------------------------ what it left behind

    def state_of(self, entity_id: EntityId) -> str:
        """The state the HOUSE holds for an entity: what really happened."""
        state = self.house.state_of(entity_id)
        assert state is not None, entity_id
        return state.state

    def records(self, kind: AuditKind, reason: ReasonCode | None = None) -> list[AuditRecord]:
        """The audit records of one kind, optionally of one reason, oldest first."""
        of_kind = self.audit.of_kind(kind)
        return [r for r in of_kind if reason is None or r.reason is reason]


@contextlib.asynccontextmanager
async def open_cottage(
    furnish: Callable[[FakeHouse], None] | None = None,
    clients: ClientsDocument | None = None,
    *,
    household_file: Path | None = None,
    mailbox: Mailbox | None = None,
    policy: PolicyDocument | None = None,
) -> AsyncGenerator[Cottage]:
    """A fresh cottage whose app has started: clients loaded, the mirror synced, watchers up.

    `furnish` adds to the house before the server first looks at it, `clients` replaces Elm
    Cottage's clients.yaml and `policy` its policy.yaml. The ASGI lifespan is driven inside ONE
    task (`_running`), so the task groups the app opens at start-up are closed by the task that
    opened them.
    """
    keys = InMemoryKeySource(clients or elm_clients())
    cottage = Cottage(
        keys, household_file=household_file, mailbox=mailbox, policy=policy or elm_policy()
    )
    if furnish is not None:
        furnish(cottage.house)
    async with _running(cottage):
        yield cottage


@contextlib.asynccontextmanager
async def restarted(
    stopped: Cottage, *, policy: PolicyDocument | None = None
) -> AsyncGenerator[Cottage]:
    """The server started again, as systemd does it, over everything that outlives a process.

    That is the house, the time, clients.yaml, policy.yaml (`policy`, when the owner edited it
    in between), the audit trail, the outbox file and the scenes file. Challenges, taint, the
    replay book and what `undo` remembers lived in the process that is gone.
    """
    cottage = Cottage(
        stopped.keys,
        stopped.clock,
        audit=stopped.audit,
        outbox_store=stopped.outbox_store,
        scene_store=stopped.scene_store,
        outlived=stopped.house,
        policy=stopped.policy if policy is None else policy,
    )
    async with _running(cottage):
        yield cottage


@contextlib.asynccontextmanager
async def _running(cottage: Cottage) -> AsyncGenerator[None]:
    """Drive the ASGI lifespan as a server would, inside ONE task, around a scenario."""
    inbox: asyncio.Queue[Message] = asyncio.Queue()
    answers: asyncio.Queue[Message] = asyncio.Queue()
    inbox.put_nowait({"type": "lifespan.startup"})
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    lifespan = asyncio.ensure_future(cottage.app(scope, inbox.get, answers.put))
    try:
        started = await asyncio.wait_for(answers.get(), WAIT_S)
        assert started["type"] == "lifespan.startup.complete", started
        await cottage.clock.advance(SETTLED_S)
        yield
    finally:
        inbox.put_nowait({"type": "lifespan.shutdown"})
        await asyncio.wait_for(lifespan, WAIT_S)


def _settings(household_file: Path | None = None) -> Settings:
    """Valid standalone settings. With every double injected, only `household_file` is read."""
    nowhere = Path("elm-cottage-is-in-memory")
    return Settings(
        mode="standalone",
        ha_url="wss://homeassistant.invalid/api/websocket",
        ha_token_file=nowhere / "ha-token",
        policy_file=nowhere / "policy.yaml",
        clients_file=nowhere / "clients.yaml",
        data_dir=nowhere,
        household_file=household_file,
    )


def _message_of(response: httpx2.Response) -> dict[str, Any]:
    """The JSON-RPC message of a response; empty for a bare HTTP refusal (the gate, the bearer).

    The app answers a call that ends within 15 REAL seconds as JSON, which on virtual time is
    every call, so an event stream is never read here.
    """
    try:
        message: Any = response.json()
    except ValueError:
        return {}
    return cast("dict[str, Any]", message) if isinstance(message, dict) else {}

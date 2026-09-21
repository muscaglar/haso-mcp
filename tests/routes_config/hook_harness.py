"""What the route tests share: the three routes built on doubles, driven through httpx2.

Nothing here binds a socket. `httpx2.ASGITransport` hands each request straight to the Starlette
application that holds the routes, and time is a `FakeClock`.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta

import httpx2
from starlette.applications import Starlette
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.context import CallContext
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.outbox import AnnouncementDraft
from haso_house.ports.application import AnnounceUseCase
from haso_house.testing.builders import automation_client, client_entry
from haso_house.testing.elm_cottage import AUTOMATIONS_KEY, elm_clients
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.recording_guard import RecordingCallGuard
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_clients import StaticClientDirectory
from haso_mcp.routes import build_routes

BASE_URL = "http://127.0.0.1:8765"
HOOK = "/hooks/announce"
METRICS_PAGE = b"# TYPE haso_contract_version gauge\nhaso_contract_version 1.0\n"

LAPSED_AUTOMATIONS_KEY = "elm-garden-automations-test-key"
"""The key of an automation whose `not_after` passed yesterday."""

PAUSED_AUTOMATIONS_KEY = "elm-paused-automations-test-key"
"""The key of an automation that is suspended."""

WASHING_DONE = {"target": "kitchen-node", "text": "The washing machine has finished."}
"""The smallest usable body."""


def hook_clients() -> ClientsDocument:
    """Elm Cottage's clients, plus an automation with an expired key and a suspended one."""
    elm = elm_clients()
    lapsed = client_entry(
        automation_client("garden-automations"),
        LAPSED_AUTOMATIONS_KEY,
        not_after=ELM_EPOCH - timedelta(days=1),
    )
    paused = client_entry(
        replace(automation_client("paused-automations"), suspended=True), PAUSED_AUTOMATIONS_KEY
    )
    return ClientsDocument(elm.serial, (*elm.entries, lapsed, paused))


class ScriptedAnnounce:
    """The adapter's own stub of `AnnounceUseCase`: answers what it was told, remembers the call.

    Attributes:
        answer: The envelope the next call returns.
        crash: When set, the next call raises it instead, as a bug in a use case would.
        calls: Every (context, draft) it was handed, in order.
    """

    def __init__(self) -> None:
        self.answer = ToolEnvelope.ok(detail={"id": "item-1"})
        self.crash: Exception | None = None
        self.calls: list[tuple[CallContext, AnnouncementDraft]] = []

    async def announce(self, ctx: CallContext, draft: AnnouncementDraft) -> ToolEnvelope:
        """Remember the call and answer as scripted."""
        self.calls.append((ctx, draft))
        if self.crash is not None:
            raise self.crash
        return self.answer


class TimedCallGuard(RecordingCallGuard):
    """The frozen recording guard, which drops `started`, plus a memory of it.

    Attributes:
        started: The `started` reading of every `conclude`, in order.
    """

    def __init__(self) -> None:
        super().__init__()
        self.started: list[float] = []

    async def conclude(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        started: float,
        *,
        tainted: bool | None = None,
        text: str | None = None,
    ) -> ToolEnvelope:
        """Remember when the call says it began, then record it as the frozen guard does."""
        self.started.append(started)
        return await super().conclude(ctx, envelope, started, tainted=tainted, text=text)


def behind_a_body_cap(app: ASGIApp, limit: int) -> ASGIApp:
    """Put `app` behind a stand-in for the body cap of the pre-authentication gate.

    The gate is another package, so its documented behaviour is repeated here: once the body
    passes `limit` bytes the app is told the client went away (how ASGI says "stop reading"),
    whatever the app then answers or raises is dropped, and 413 is answered in its place.
    """

    async def capped(scope: Scope, receive: Receive, send: Send) -> None:
        left, over = limit, False

        async def capped_receive() -> Message:
            nonlocal left, over
            message = {"type": "http.disconnect"} if over else await receive()
            if message["type"] == "http.request":
                left -= len(message.get("body", b""))
                if left < 0:
                    over = True
                    return {"type": "http.disconnect"}
            return message

        async def unless_cut_off(message: Message) -> None:
            if not over:
                await send(message)

        try:
            await app(scope, capped_receive, unless_cut_off)
        except Exception:
            if not over:
                raise
        if over:
            await send({"type": "http.response.start", "status": 413, "headers": []})
            await send({"type": "http.response.body", "body": b"request body too large\n"})

    return capped


@dataclass
class HookHarness:
    """The routes on their doubles. `app` is what a request goes to; a test may wrap it."""

    announce: ScriptedAnnounce = field(default_factory=ScriptedAnnounce)
    guard: TimedCallGuard = field(default_factory=TimedCallGuard)
    clock: FakeClock = field(default_factory=FakeClock)
    ids: SequentialIdSource = field(default_factory=lambda: SequentialIdSource("request"))
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    scrapes: list[bytes] = field(default_factory=list[bytes])
    directory: StaticClientDirectory = field(init=False)
    app: ASGIApp = field(init=False)

    def __post_init__(self) -> None:
        use_case: AnnounceUseCase = self.announce  # pyright checks that the stub fits the port
        self.directory = StaticClientDirectory(hook_clients(), self.clock)
        self.app = Starlette(
            routes=build_routes(
                announce=use_case,
                clients=self.directory,
                guard=self.guard,
                metrics_page=self._render_metrics,
                clock=self.clock,
                ids=self.ids,
                telemetry=self.telemetry,
            )
        )

    def http(self) -> httpx2.AsyncClient:
        """A client whose requests go straight into `app`, with no socket in between."""
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app), base_url=BASE_URL)

    async def post(
        self,
        body: object = WASHING_DONE,
        *,
        key: str | None = AUTOMATIONS_KEY,
        raw: bytes | None = None,
    ) -> httpx2.Response:
        """POST to the hook: `body` as JSON (or `raw` bytes as they are), with `key` as bearer."""
        headers = {} if key is None else {"Authorization": f"Bearer {key}"}
        async with self.http() as http:
            if raw is not None:
                return await http.post(HOOK, content=raw, headers=headers)
            return await http.post(HOOK, json=body, headers=headers)

    def _render_metrics(self) -> bytes:
        self.scrapes.append(METRICS_PAGE)
        return METRICS_PAGE

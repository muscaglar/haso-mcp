"""The real container over Elm Cottage, served without a socket.

Everything inside the container is production code. Only the outside world is a double, injected
through `Overrides`: Home Assistant (`FakeHaLink` over the in-memory house), the clock, the ids,
telemetry, the audit sink, the outbox store, the key source and the policy document. With all of
them given the container touches no file, so the paths in `elm_settings` need not exist.

`InMemoryServer` stands in for uvicorn: it drives the app's ASGI lifespan, waits until it is
cancelled and then shuts the app down, which is all `Container.run` asks of a server. Requests
reach the same app through `httpx2.ASGITransport`.
"""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
from starlette.types import ASGIApp, Message

from haso_house.domain import TURN_META_KEY
from haso_house.testing import (
    FakeClock,
    FakeHaLink,
    FakeHouse,
    InMemoryAuditSink,
    InMemoryKeySource,
    InMemoryOutboxStore,
    RecordingTelemetry,
    SequentialIdSource,
    elm_clients,
    elm_cottage,
    elm_policy,
)
from haso_mcp.app.container import Container, Overrides
from haso_mcp.asgi import ServerStartError
from haso_mcp.config import Settings

BASE_URL = "http://127.0.0.1:8765"
MODERN = "2026-07-28"

CLEAN_TURN: dict[str, Any] = {
    "session_id": "kitchen-node-s1",
    "wake_word": True,
    "tainted": False,
    "sources": [],
    "transcript": "turn on the kitchen ceiling light",
}
"""The claims of an untainted turn that began with a wake word: nothing asks for confirmation."""

KITCHEN_LIGHT_ON: dict[str, Any] = {
    "action": "turn_on",
    "targets": {"entity_ids": ["light.kitchen_ceiling"]},
    "idempotency_key": "turn-7",
}
"""A KEY_ALONE `act` for the kitchen node: one light in its own room."""


def elm_settings(root: Path, **changed: Any) -> Settings:
    """Valid standalone settings. Nothing under `root` is read while every double is injected."""
    elm: dict[str, Any] = {
        "mode": "standalone",
        "ha_url": "wss://homeassistant.invalid/api/websocket",
        "ha_token_file": root / "ha-token",
        "policy_file": root / "policy.yaml",
        "clients_file": root / "clients.yaml",
        "data_dir": root,
    }
    return Settings(**(elm | changed))


class InMemoryServer:
    """What uvicorn does with an app, minus the socket: start it, wait, shut it down.

    Like `haso_mcp.asgi.serve` it knows of a failed start-up only THAT it failed, and of a failed
    shutdown nothing (uvicorn logs it), so what `Container.run` says went wrong, the container
    found out by itself.

    Attributes:
        started: Set once the app has answered its start-up, either way.
        answers: The lifespan messages the app sent, in order.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.answers: list[str] = []

    async def __call__(self, app: ASGIApp) -> None:
        inbox: asyncio.Queue[Message] = asyncio.Queue()
        inbox.put_nowait({"type": "lifespan.startup"})
        scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
        lifespan = asyncio.ensure_future(app(scope, inbox.get, self._send))
        lifespan.add_done_callback(lambda _: self.started.set())
        try:
            await self.started.wait()
            if self.answers != ["lifespan.startup.complete"]:
                raise ServerStartError("the start-up failed")
            await asyncio.Event().wait()  # serving, until cancelled
        finally:
            inbox.put_nowait({"type": "lifespan.shutdown"})
            await asyncio.gather(lifespan, return_exceptions=True)

    async def _send(self, message: Message) -> None:
        self.answers.append(message["type"])
        self.started.set()


@dataclass(slots=True)
class Elm:
    """One container over Elm Cottage, with the doubles a test pokes and reads."""

    clock: FakeClock = field(default_factory=FakeClock)
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    audit: InMemoryAuditSink = field(default_factory=InMemoryAuditSink)
    key_source: InMemoryKeySource = field(default_factory=lambda: InMemoryKeySource(elm_clients()))
    server: InMemoryServer = field(default_factory=InMemoryServer)
    house: FakeHouse = field(init=False)
    link: FakeHaLink = field(init=False)

    def __post_init__(self) -> None:
        self.house = elm_cottage(self.clock)
        self.link = FakeHaLink(self.house, self.clock)

    def overrides(self) -> Overrides:
        """Every double at once: a container built with these touches no file and no network."""
        return Overrides(
            ha_link=self.link,
            clock=self.clock,
            ids=SequentialIdSource(),
            telemetry=self.telemetry,
            audit=self.audit,
            outbox_store=InMemoryOutboxStore(),
            key_source=self.key_source,
            policy=elm_policy(),
            serve=self.server,
        )

    def container(
        self, root: Path, overrides: Overrides | None = None, **settings: Any
    ) -> Container:
        """Build the container. Call it once per test: an app's lifespan runs only once."""
        return Container(elm_settings(root, **settings), overrides or self.overrides())


WAIT_S = 5.0
"""A real-time bound on waits that need NO virtual time, so a stuck one fails instead of hanging."""


@dataclass(slots=True)
class Running:
    """A container whose `run` is being served, and the task that serves it."""

    elm: Elm
    container: Container
    serving: asyncio.Task[None]

    @classmethod
    async def start(cls, elm: Elm, container: Container) -> Running:
        """Serve `container.run()` and return once its start-up is over, however it ended.

        A start-up needs no virtual time to pass, so one that is not over within `WAIT_S` is
        waiting on a clock nobody advances: that fails the test.
        """
        serving = asyncio.create_task(container.run())
        try:
            await asyncio.wait_for(elm.server.started.wait(), WAIT_S)
        except TimeoutError:
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
            raise
        await elm.clock.settle()  # the mirror loads Elm Cottage
        return cls(elm, container, serving)

    def http(self, key: str | None = None) -> httpx2.AsyncClient:
        """A plain HTTP client of the app, presenting `key` as its bearer key."""
        headers = {} if key is None else {"Authorization": f"Bearer {key}"}
        transport = httpx2.ASGITransport(app=self.container.app)
        return httpx2.AsyncClient(transport=transport, base_url=BASE_URL, headers=headers)

    async def stop(self) -> None:
        """Cancel `run`, as the command line does, and wait for the shutdown to finish."""
        self.serving.cancel()
        await asyncio.gather(self.serving, return_exceptions=True)


def calls_of(monkeypatch: pytest.MonkeyPatch, owner: type, method: str) -> list[str]:
    """Let `owner.method` run as it is, and note each call of it."""
    calls: list[str] = []
    real: Callable[..., Any] = getattr(owner, method)

    def noted(*args: Any, **kwargs: Any) -> Any:
        calls.append(method)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, method, noted)
    return calls


def send_hangup() -> None:
    """Send this process a SIGHUP, which `Container.run` takes as "reload the clients now".

    Guarded: with no handler installed the default action would kill the whole test run, and
    that would look like a broken machine, not like a red test.
    """
    assert signal.getsignal(signal.SIGHUP) is not signal.SIG_DFL, "run() is not being served"
    os.kill(os.getpid(), signal.SIGHUP)


def mcp_request(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """The keyword arguments of `http.post` for one modern-era request."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
        TURN_META_KEY: CLEAN_TURN,
    }
    params = {**(params or {}), "_meta": meta}
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
    }
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return {"json": body, "headers": headers}


def act_request(arguments: dict[str, Any]) -> dict[str, Any]:
    """One modern-era `tools/call act`."""
    return mcp_request("tools/call", {"name": "act", "arguments": arguments})

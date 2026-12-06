"""A small MCP client for the demo: one JSON-RPC request at a time, straight into the ASGI app.

It speaks the same wire format as a real voice node (protocol `2026-07-28`, a bearer key, and the
turn claims in `_meta`), but over an in-process transport, so the tour needs no port and no
network. `running` drives the app's start-up and shutdown the way a web server would.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
from typing import Any, cast

import httpx2
from starlette.types import ASGIApp, Message

from haso_house.domain import ENVELOPE_META_KEY, TURN_META_KEY

PROTOCOL = "2026-07-28"
"""The MCP protocol version the server speaks."""

VOICE = "/voice/mcp"
"""Where a voice node's tools are served."""

OPERATOR = "/operator/mcp"
"""Where an operator's read-only tools are served."""

_START_LIMIT_S = 10.0
"""Real seconds the app may take to start or stop before the demo gives up on it."""


@dataclass(frozen=True, slots=True)
class Reply:
    """One answer of the server: the JSON-RPC message, read the way a client reads it."""

    message: Mapping[str, Any]

    @property
    def result(self) -> Mapping[str, Any]:
        """The JSON-RPC result; empty when the server answered with an error."""
        return self.message.get("result", {})

    @property
    def state(self) -> str | None:
        """The sealed `requestState` of a confirmation round; None for a final answer."""
        return self.result.get("requestState")

    @property
    def envelope(self) -> Mapping[str, Any]:
        """The ToolEnvelope: every tool answers with one, a refusal included."""
        if self.state is not None:
            return self.result["_meta"][ENVELOPE_META_KEY]
        return self.result.get("structuredContent", {})

    @property
    def outcome(self) -> str:
        """`status`, or `status / reason` when there is a reason: what a client switches on."""
        status, reason = self.envelope.get("status"), self.envelope.get("reason")
        return f"{status}" if reason is None else f"{status} / {reason}"

    @property
    def say(self) -> str | None:
        """The sentence the server wrote for a speaker to say, if any."""
        return self.envelope.get("say")

    @property
    def detail(self) -> Mapping[str, Any]:
        """The structured detail of the answer; empty when it has none."""
        return self.envelope.get("detail", {})


def claims(session: str, *, tainted: bool = False) -> dict[str, Any]:
    """The turn claims a node sends: a turn that began with a wake word, clean unless `tainted`."""
    return {
        "session_id": session,
        "wake_word": True,
        "tainted": tainted,
        "sources": ["web"] if tainted else [],
        "transcript": "",
    }


class DemoClient:
    """Calls the tools of an ASGI app as a node or an operator would, with a bearer key."""

    def __init__(self, app: ASGIApp) -> None:
        """Talk to `app`, which must already be running (see `running`)."""
        self._app = app

    async def call(
        self,
        key: str,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        turn: Mapping[str, Any] | None = None,
        state: str | None = None,
        mount: str = VOICE,
    ) -> Reply:
        """One `tools/call`; `state` makes it the retry of a confirmation round."""
        params: dict[str, Any] = {"name": tool, "arguments": dict(arguments)}
        if state is not None:
            params["requestState"] = state
        meta = {} if turn is None else {TURN_META_KEY: dict(turn)}
        return await self._rpc(key, "tools/call", params, meta, mount)

    async def tool_names(self, key: str, mount: str) -> list[str]:
        """The names of the tools this key opens on `mount`, as `tools/list` gives them."""
        reply = await self._rpc(key, "tools/list", {}, {}, mount)
        return [tool["name"] for tool in reply.result.get("tools", [])]

    async def _rpc(
        self,
        key: str,
        method: str,
        params: dict[str, Any],
        meta: dict[str, Any],
        mount: str,
    ) -> Reply:
        protocol: dict[str, Any] = {
            "io.modelcontextprotocol/protocolVersion": PROTOCOL,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params | {"_meta": protocol | meta},
        }
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
            "Mcp-Method": method,
        }
        if "name" in params:
            headers["Mcp-Name"] = str(params["name"])
        transport = httpx2.ASGITransport(app=self._app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as web:
            response = await web.post(mount, json=body, headers=headers)
        try:
            message: Any = response.json()
        except ValueError:
            message = {}
        return Reply(cast("dict[str, Any]", message) if isinstance(message, dict) else {})


@contextlib.asynccontextmanager
async def running(app: ASGIApp) -> AsyncGenerator[None]:
    """Start the app (clients loaded, house mirrored, watchers up), and stop it on exit.

    The ASGI lifespan runs inside ONE task, so the task groups the app opens at start-up are
    closed by the task that opened them.

    Raises:
        RuntimeError: The app did not start.
    """
    inbox: asyncio.Queue[Message] = asyncio.Queue()
    answers: asyncio.Queue[Message] = asyncio.Queue()
    inbox.put_nowait({"type": "lifespan.startup"})
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    lifespan = asyncio.ensure_future(app(scope, inbox.get, answers.put))
    try:
        started = await asyncio.wait_for(answers.get(), _START_LIMIT_S)
        if started["type"] != "lifespan.startup.complete":
            raise RuntimeError(f"the demo server did not start: {started.get('message', '')}")
        yield
    finally:
        inbox.put_nowait({"type": "lifespan.shutdown"})
        await asyncio.wait_for(lifespan, _START_LIMIT_S)

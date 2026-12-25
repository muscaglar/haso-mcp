"""Every call is one POST. Any other method on a mount is turned away before the SDK sees it.

The SDK answers a plain GET with an event stream that nothing here ever writes to. It counted
towards no limit, and it stayed open after its key was taken out of clients.yaml.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.types import Message, Receive, Scope, Send

from haso_house.domain import AuditKind
from haso_house.testing import KITCHEN_NODE_KEY, Elm
from tests.e2e.harness import BASE_URL, VOICE, WAIT_S, Cottage, act, open_cottage, turn

TAKES_POSTS = (405, "POST")


@pytest.mark.parametrize("mount", ["/voice/mcp", "/operator/mcp", "/household/mcp"])
@pytest.mark.parametrize("key", [KITCHEN_NODE_KEY, "elm-nobody-has-this-test-key", None])
async def test_no_other_method_opens_anything_on_a_mount_with_a_key_or_without_one(
    mount: str, key: str | None
) -> None:
    async with open_cottage() as cottage, cottage.http(key) as http:
        for method in ("GET", "HEAD", "DELETE", "OPTIONS", "PUT"):
            stream = {"Accept": "text/event-stream"}
            answer = await asyncio.wait_for(http.request(method, mount, headers=stream), WAIT_S)
            assert (answer.status_code, answer.headers["allow"]) == TAKES_POSTS, method

        assert cottage.records(AuditKind.AUTH) == [], "no key was looked at, so none failed"


async def test_the_plain_routes_go_on_answering_a_get() -> None:
    async with open_cottage() as cottage, cottage.http(None) as http:
        assert (await http.get("/healthz")).status_code == 200


class _WithASession:
    """The app, as a client sees a server that keeps sessions: the handshake answers with an id.

    That id is what the SDK's client waits for before it opens its stream of server messages.
    """

    def __init__(self, cottage: Cottage) -> None:
        self._app = cottage.app
        self.answered: list[tuple[str, int]] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def named(message: Message) -> None:
            if message["type"] == "http.response.start":
                self.answered.append((scope["method"], message["status"]))
                headers = [*message["headers"], (b"mcp-session-id", b"elm-session-1")]
                message = {**message, "headers": headers}
            await send(message)

        await self._app(scope, receive, named)


async def test_a_client_of_an_older_protocol_works_on_without_its_stream() -> None:
    # After the handshake it asks for a stream of what the server has to say. 405 is how the
    # protocol says that there is none, and the client then makes its calls as before.
    async with open_cottage() as cottage:
        app = _WithASession(cottage)
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {KITCHEN_NODE_KEY}"},
        )
        connection = streamable_http_client(f"{BASE_URL}{VOICE}", http_client=http)
        async with http, Client(connection, mode="legacy") as node:
            while ("GET", 405) not in app.answered:
                await asyncio.wait_for(node.list_tools(), WAIT_S)
            meta: Any = {"io.github.voice-node/turn": turn()}
            done = await node.call_tool("act", act("turn_on", ids=[Elm.kitchen_ceiling]), meta=meta)

        assert done.structured_content is not None
        assert done.structured_content["status"] == "ok"
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"
    assert {status for method, status in app.answered if method == "POST"} <= {200, 202}

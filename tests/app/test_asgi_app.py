"""The composed ASGI app, reached as a client reaches it, with real keys and no socket.

A smoke test of the composition: that the gate, the mounts, their verifiers, the routes and the
lifespan are put together. What each of them does in depth is tested in its own package, and the
end-to-end suite lives in `tests/e2e`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp.server import Server
from starlette.applications import Starlette

from haso_house.domain import AuditKind, Mount
from haso_house.testing import (
    AUTOMATIONS_KEY,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    FakeClock,
    StaticClientDirectory,
    elm_clients,
)
from haso_house.testing import Elm as ElmIds
from haso_mcp.asgi import (
    GRACEFUL_SHUTDOWN_S,
    NonLoopbackBindError,
    ServerStartError,
    _Uvicorn,  # pyright: ignore[reportPrivateUsage]  # its signal handling has no public face
    build_asgi_app,
    serve,
    uvicorn_config,
)
from haso_mcp.auth import StaticKeyVerifier
from tests.app.harness import (
    BASE_URL,
    KITCHEN_LIGHT_ON,
    WAIT_S,
    InMemoryServer,
    Running,
    act_request,
    mcp_request,
)

ANNOUNCEMENT = {"target": "kitchen-node", "text": "The washing machine has finished."}


async def test_a_key_alone_act_goes_all_the_way_to_the_house_and_back(running: Running) -> None:
    async with running.http(KITCHEN_NODE_KEY) as http:
        answer = await http.post("/voice/mcp", **act_request(KITCHEN_LIGHT_ON))

    assert answer.status_code == 200
    envelope = answer.json()["result"]["structuredContent"]
    assert envelope["status"] == "ok"
    assert envelope["detail"]["changed"] == [ElmIds.kitchen_ceiling]
    state = running.elm.house.state_of(ElmIds.kitchen_ceiling)
    assert state is not None
    assert state.state == "on"
    (call,) = running.elm.audit.of_kind(AuditKind.TOOL_CALL)
    assert call.client_id == "kitchen-node", "the principal is the key's owner"


async def test_the_process_is_alive_while_home_assistant_is_gone(running: Running) -> None:
    running.elm.link.disconnect()
    await running.elm.clock.settle()

    async with running.http() as http:  # liveness needs no key
        answer = await http.get("/healthz")

    assert answer.status_code == 200
    assert answer.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("path", "key", "status"),
    [
        ("/voice/mcp", KITCHEN_NODE_KEY, 200),
        ("/voice/mcp", LAPTOP_KEY, 403),
        ("/voice/mcp", None, 401),
        ("/operator/mcp", LAPTOP_KEY, 200),
        ("/operator/mcp", KITCHEN_NODE_KEY, 403),
        ("/operator/mcp", None, 401),
    ],
)
async def test_each_mount_is_served_behind_its_own_verifier(
    running: Running, path: str, key: str | None, status: int
) -> None:
    async with running.http(key) as http:
        answer = await http.post(path, **mcp_request("tools/list"))

    assert answer.status_code == status
    if status == 200:  # the right verifier let it in AND that mount's session manager is running
        assert answer.json()["result"]["tools"]


async def test_no_session_is_kept_even_for_a_client_that_asks_for_a_handshake(
    running: Running,
) -> None:
    # The wire agreement: every request is a self-contained POST. Only a handshake-era client
    # could be given a session at all, so that is who asks.
    hello: dict[str, Any] = {"protocolVersion": "2025-06-18", "capabilities": {}}
    hello["clientInfo"] = {"name": "an-old-client", "version": "1"}
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": hello}

    async with running.http(KITCHEN_NODE_KEY) as http:
        answer = await http.post(
            "/voice/mcp", json=body, headers={"Accept": "application/json, text/event-stream"}
        )

    assert answer.status_code == 200
    assert "mcp-session-id" not in answer.headers


async def test_the_refusals_of_the_last_minute_reach_the_audit_trail_at_shutdown(
    running: Running,
) -> None:
    async with running.http("not-a-key-of-elm-cottage") as http:
        for _ in range(3):
            await http.post("/voice/mcp", **mcp_request("tools/list"))
    counts_of = running.elm.audit.of_kind
    assert [record.count for record in counts_of(AuditKind.AUTH)] == [1], "repeats are tallied"

    await running.stop()

    assert [record.count for record in counts_of(AuditKind.AUTH)] == [1, 2]


async def test_the_announce_hook_is_not_served_around_its_authentication(
    running: Running,
) -> None:
    async with running.http() as http:
        refused = await http.post("/hooks/announce", json=ANNOUNCEMENT)
    async with running.http(AUTOMATIONS_KEY) as http:
        queued = await http.post("/hooks/announce", json=ANNOUNCEMENT)

    assert refused.status_code == 401
    assert queued.status_code == 202
    assert len(running.elm.audit.of_kind(AuditKind.ANNOUNCEMENT)) == 1, "only the second one"


async def test_the_gate_stands_in_front_of_everything(running: Running) -> None:
    async with running.http(KITCHEN_NODE_KEY) as http:
        proxied = await http.get("/healthz", headers={"X-Forwarded-For": "203.0.113.7"})
        elsewhere = await http.get("/healthz", headers={"Host": "elm.example"})

    assert proxied.status_code == 403
    assert elsewhere.status_code == 421


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 404),  # it got THROUGH: these bare servers have no tools, hence "method not found"
        ({"Host": "elm.example"}, 421),
        ({"Origin": "http://elm.example"}, 403),
    ],
    ids=["a-configured-host", "another-host", "a-browser"],
)
async def test_the_sdk_itself_serves_only_the_configured_hosts_and_no_browser(
    headers: dict[str, str], status: int
) -> None:
    # No gate here (it pins the Host too): this is the SDK's own DNS-rebinding protection.
    directory = StaticClientDirectory(elm_clients(), FakeClock())
    servers: dict[str, Server[Any]] = {"voice": Server("voice"), "operator": Server("operator")}
    app = build_asgi_app(
        voice=servers["voice"],
        operator=servers["operator"],
        verifiers={mount: StaticKeyVerifier(directory, mount) for mount in Mount},
        routes=[],
        gate=lambda inner: inner,
        allowed_hosts=["127.0.0.1:*"],
        lifespan=contextlib.nullcontext,
    )
    server = InMemoryServer()
    serving = asyncio.ensure_future(server(app))
    await asyncio.wait_for(server.started.wait(), WAIT_S)
    request = act_request(KITCHEN_LIGHT_ON)
    request["headers"] |= {"Authorization": f"Bearer {KITCHEN_NODE_KEY}", **headers}

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE_URL
    ) as http:
        answer = await http.post("/voice/mcp", **request)

    serving.cancel()
    await asyncio.gather(serving, return_exceptions=True)
    assert answer.status_code == status


async def test_a_refused_origin_is_not_quoted_in_a_log(
    running: Running, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    async with running.http(KITCHEN_NODE_KEY) as http:
        request = act_request(KITCHEN_LIGHT_ON)
        request["headers"] |= {"Origin": "http://zzOriginzz.example"}
        answer = await http.post("/voice/mcp", **request)

    assert answer.status_code == 403
    assert "zzOriginzz" not in caplog.text


def test_uvicorn_is_told_one_worker_on_loopback_with_our_logging_and_no_proxy() -> None:
    app = Starlette()

    config = uvicorn_config(app, host="127.0.0.1", port=8765)

    assert (config.host, config.port, config.workers) == ("127.0.0.1", 8765, 1)
    assert config.lifespan == "on", "a start-up that fails must not be served without a house"
    assert config.log_config is None, "uvicorn's records go through the redacting root logger"
    assert config.access_log is False
    assert config.proxy_headers is False, "no proxy is in front: X-Forwarded-* is never believed"
    assert config.server_header is False
    assert config.timeout_graceful_shutdown == GRACEFUL_SHUTDOWN_S
    with pytest.raises(NonLoopbackBindError):
        uvicorn_config(app, host="0.0.0.0", port=8765)  # noqa: S104


async def test_uvicorn_giving_up_is_an_error_to_handle_not_the_end_of_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def gives_up(_self: uvicorn.Server, sockets: object = None) -> None:
        sys.exit(3)  # what uvicorn does when the start-up failed, or the address is taken

    monkeypatch.setattr(uvicorn.Server, "serve", gives_up)
    told: list[str] = []

    with pytest.raises(ServerStartError, match="exit code 3"):
        await serve(Starlette(), host="127.0.0.1", port=8765, on_exit=lambda: told.append("exit"))

    assert told == ["exit"]


async def test_a_captured_signal_is_not_raised_again_after_the_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []

    def raised_again(signum: int, _frame: object) -> None:
        seen.append(signum)

    def note_the_signal(self: uvicorn.Server, sig: int, _frame: object) -> None:
        # What uvicorn's handler does, without the process-wide exit flag the SDK's event-stream
        # library hangs on it: that flag would end every later test's streams early.
        self.should_exit = True
        self._captured_signals.append(sig)  # pyright: ignore[reportPrivateUsage]  # as uvicorn does

    monkeypatch.setattr(uvicorn.Server, "handle_exit", note_the_signal)
    previous = signal.signal(signal.SIGTERM, raised_again)
    try:
        config = uvicorn_config(Starlette(), host="127.0.0.1", port=8765)
        server = _Uvicorn(config, lambda: None)
        with server.capture_signals():
            signal.raise_signal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert server.should_exit
    assert seen == []

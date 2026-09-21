"""The ASGI composition: the gate around everything, the two MCP mounts, the plain routes.

    gate( Starlette( /healthz  /metrics  /hooks/announce
                     /voice/mcp      the voice server, behind its own key verifier
                     /operator/mcp   the operator server, behind its own key verifier ) )

Each mount is the SDK's streamable-HTTP app of one low-level `Server`: stateless (every request
is a single exchange), answering JSON or an event stream as the SDK decides (only the stream
path notices a client that hung up), with the SDK's own Host check switched on for the
configured hosts. A key gets onto a mount only with that mount's scope, which nothing but its
`StaticKeyVerifier` grants. Starlette does not run the lifespan of a mounted app, so the
parent's lifespan runs both session managers itself, inside the container's.

Beside the app, what keeps it alive: `BackgroundServices`, the tasks its lifespan owns, and
`serve`, which runs it under uvicorn as `uvicorn_config` says: one worker, on a literal loopback
address and nowhere else. This module sits below the composition root and knows no concrete
class of the core.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
from collections.abc import AsyncGenerator, Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from types import FrameType
from typing import Any

import uvicorn
from mcp.server import Server
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.routing import Mount as PathMount
from starlette.routing import Route
from starlette.types import ASGIApp

from haso_house.domain import HasoError, Mount
from haso_mcp.auth import MOUNT_SCOPE, StaticKeyVerifier

MCP_PATH = "/mcp"
"""The MCP endpoint inside each mount: `/voice/mcp` and `/operator/mcp`."""

GRACEFUL_SHUTDOWN_S = 5
"""How long uvicorn lets open requests finish once an exit began. A run cut off by it is not
lost: the executor shields it, and the app's shutdown drains it."""

_ISSUER = AnyHttpUrl("https://haso.invalid")
"""The SDK insists on an issuer. Keys are static, so there is none, and this one cannot resolve."""


def build_asgi_app(
    *,
    voice: Server[Any],
    operator: Server[Any],
    verifiers: Mapping[Mount, StaticKeyVerifier],
    routes: Sequence[Route],
    gate: Callable[[ASGIApp], ASGIApp],
    allowed_hosts: Sequence[str],
    lifespan: Callable[[], AbstractAsyncContextManager[None]],
) -> ASGIApp:
    """Compose the server's one ASGI app. Build it once: a session manager runs only once.

    Args:
        voice: The server object of `/voice/mcp`.
        operator: The server object of `/operator/mcp`, a separate object.
        verifiers: The key verifier of each of the two mounts, over the SAME client directory.
        routes: The plain HTTP routes served beside the mounts.
        gate: Wraps the finished app in the pre-authentication gate, so nothing is served
            around it.
        allowed_hosts: The `Host` values the SDK accepts (`name:*` is any port). A request
            that carries an `Origin` is refused: no browser is a client of this server.
        lifespan: The container's own start-up and shutdown. Entered first and left last, so
            the house is ready before a request is served and outlives the last one.
    """
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=list(allowed_hosts), allowed_origins=[]
    )
    servers = {Mount.VOICE: voice, Mount.OPERATOR: operator}
    mounted = [
        PathMount(f"/{mount.value}", app=_mcp_app(server, mount, verifiers[mount], security))
        for mount, server in servers.items()
    ]

    @contextlib.asynccontextmanager
    async def whole_lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with lifespan(), voice.session_manager.run(), operator.session_manager.run():
            yield

    return gate(Starlette(routes=[*routes, *mounted], lifespan=whole_lifespan))


def _mcp_app(
    server: Server[Any],
    mount: Mount,
    verifier: StaticKeyVerifier,
    security: TransportSecuritySettings,
) -> Starlette:
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=False,
        transport_security=security,
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=_ISSUER, resource_server_url=None, required_scopes=[MOUNT_SCOPE[mount]]
        ),
    )


class BackgroundServiceError(HasoError):
    """A background service ended on its own. They run until cancelled, so serving must end."""


class BackgroundServices:
    """The tasks an app's lifespan owns: started in order, watched, stopped newest first.

    A service is a coroutine function that runs until it is cancelled. One that ends any other
    way, with an error or by returning, has crashed: `failure` keeps the first such end and
    `crashed` is set, so that whoever serves the app can stop serving. Nothing is restarted
    here: the process restarts as a whole, which is better than serving without, say, the task
    that revokes keys.
    """

    def __init__(self) -> None:
        self.crashed = asyncio.Event()
        self.failure: BackgroundServiceError | None = None
        self._tasks: list[asyncio.Task[None]] = []

    def start(self, name: str, run: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Start one service as the task `haso-<name>`. Call it in dependency order."""
        task = asyncio.create_task(run(), name=f"haso-{name}")
        task.add_done_callback(self._ended)
        self._tasks.append(task)

    async def stop(self) -> None:
        """Cancel every service, newest first, and return once all of them have ended.

        EVERY one is cancelled before any is awaited, so that a caller which is itself cancelled
        while it waits here cannot leave one running.
        """
        tasks, self._tasks = self._tasks[::-1], []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _ended(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return  # the normal end: `stop` cancelled it
        cause = task.exception()
        how = type(cause).__name__ if cause else "it returned"  # a class, never a message
        failure = BackgroundServiceError(f"{task.get_name()} ended on its own ({how})")
        failure.__cause__ = cause
        self.failure = self.failure or failure
        self.crashed.set()


class NonLoopbackBindError(HasoError):
    """The settings ask for a listener that is not on loopback. v0.1 has no TLS: refused."""


def refuse_public_listener(host: str) -> None:
    """Raise `NonLoopbackBindError` unless `host` is a literal loopback address.

    The settings model says the same. Said again by the container and where the listener is
    made, so that settings built without validation cannot open the house to the network.
    """
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name, `localhost` included: what it resolves to is not ours to say
        loopback = False
    if not loopback:
        raise NonLoopbackBindError("v0.1 binds to a literal loopback address only")


def uvicorn_config(app: ASGIApp, *, host: str, port: int) -> uvicorn.Config:
    """How uvicorn serves `app`. Binds nothing, so every choice here can be asserted in a test.

    ONE worker, because challenges, taint and rate limits are in-process state. The lifespan is
    required: without it the house never starts. uvicorn gets no logging configuration of its
    own, so its records reach the redacting root logger. No proxy is ever in front, so no
    `X-Forwarded-*` header is believed.

    Raises:
        NonLoopbackBindError: `host` is not a literal loopback address.
    """
    refuse_public_listener(host)
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        workers=1,
        lifespan="on",
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )


class ServerStartError(HasoError):
    """uvicorn gave up before it served: the app's start-up failed, or the address is taken."""


async def serve(app: ASGIApp, *, host: str, port: int, on_exit: Callable[[], None]) -> None:
    """Serve `app`, its lifespan included, until cancelled or signalled (SIGINT, SIGTERM).

    A cancellation asks uvicorn to exit and WAITS for it: its exit runs the app's shutdown.

    Args:
        app: The application `build_asgi_app` returned.
        host: The literal loopback address to listen on.
        port: The TCP port.
        on_exit: Called as soon as an exit begins, BEFORE uvicorn waits for open connections.
            A node's listen stream never ends by itself and would hold every shutdown until
            `GRACEFUL_SHUTDOWN_S`; closing the outbox cue here ends those streams first.

    Raises:
        ServerStartError: uvicorn gave up before it served. It has logged why; when it was the
            app's start-up that failed, the app knows better and the caller should say that.
    """
    server = _Uvicorn(uvicorn_config(app, host=host, port=port), on_exit)
    serving = asyncio.ensure_future(_without_exiting(server))
    try:
        await asyncio.shield(serving)
    finally:
        on_exit()
        server.should_exit = True
        await serving


async def _without_exiting(server: uvicorn.Server) -> None:
    # uvicorn EXITS THE PROCESS when it cannot start. Caught here, inside its own task: a
    # SystemExit that leaves a task stops the whole event loop, and with it every shutdown.
    try:
        await server.serve()
    except SystemExit as gave_up:
        told = f"uvicorn gave up before serving (exit code {gave_up.code}); it has logged why"
        raise ServerStartError(told) from None


class _Uvicorn(uvicorn.Server):
    """uvicorn, which says that an exit began when the signal arrives."""

    def __init__(self, config: uvicorn.Config, on_exit: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_exit = on_exit
        self._loop = asyncio.get_running_loop()

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        """Runs as a signal handler: all it may do with the loop is ask it."""
        self._loop.call_soon_threadsafe(self._on_exit)
        super().handle_exit(sig, frame)

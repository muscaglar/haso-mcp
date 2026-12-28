"""The ASGI composition: the gate around everything, the MCP mounts, the plain routes.

Also what keeps the app alive: `BackgroundServices` and `serve` (uvicorn, one worker, loopback).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator, Mapping, Sequence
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
from haso_house.ports import crash_site
from haso_mcp.auth import MOUNT_SCOPE, StaticKeyVerifier

MCP_PATH = "/mcp"
"""The MCP endpoint inside each mount: `/voice/mcp`, `/operator/mcp`, `/household/mcp`."""

GRACEFUL_SHUTDOWN_S = 5
"""Seconds uvicorn lets open requests finish once an exit began."""

_ISSUER = AnyHttpUrl("https://haso.invalid")
"""The SDK insists on an issuer. Keys are static, so there is none, and this one cannot resolve."""

_SDK_HEADER_LOGGER = "mcp.server.transport_security"
"""The SDK quotes a refused `Host` or `Origin` header in a warning. The gate and the auth journal
already report both refusals in fixed words, so this logger keeps errors only."""
_EVENT_STREAM_LOGGER = "sse_starlette"
"""It writes each chunk it sends at debug: the ANSWER of a client of an older protocol, an outbox
address with its token included. Neither may be in a log at any level."""


def build_asgi_app(
    *,
    voice: Server[Any],
    operator: Server[Any],
    verifiers: Mapping[Mount, StaticKeyVerifier],
    routes: Sequence[Route],
    gate: Callable[[ASGIApp], ASGIApp],
    allowed_hosts: Sequence[str],
    lifespan: Callable[[], AbstractAsyncContextManager[None]],
    household: Server[Any] | None = None,
) -> ASGIApp:
    """Compose the server's one ASGI app. Build it once: a session manager runs only once.

    `lifespan` is entered first and left last, around every session manager; `allowed_hosts`
    takes `name:*` for any port, and a request that carries an `Origin` is refused. The household
    mount exists only when `household` is given.
    """
    logging.getLogger(_SDK_HEADER_LOGGER).setLevel(logging.ERROR)
    logging.getLogger(_EVENT_STREAM_LOGGER).setLevel(logging.INFO)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=list(allowed_hosts), allowed_origins=[]
    )
    servers = {Mount.VOICE: voice, Mount.OPERATOR: operator}
    if household is not None:
        servers[Mount.HOUSEHOLD] = household
    mounted = [
        PathMount(f"/{mount.value}", app=_mcp_app(server, mount, verifiers[mount], security))
        for mount, server in servers.items()
    ]

    @contextlib.asynccontextmanager
    async def whole_lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(lifespan())
            for server in servers.values():
                await stack.enter_async_context(server.session_manager.run())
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

    A service runs until cancelled; one that ends any other way sets `crashed` and the first such
    end is kept in `failure` and told to `on_crash(task name, error class, where it rose)`.
    Nothing is restarted.
    """

    def __init__(self, on_crash: Callable[[str, str, str | None], None] | None = None) -> None:
        self._on_crash = on_crash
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

        All are cancelled before any is awaited, so a cancelled caller cannot leave one running.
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
        if self._on_crash is not None:
            where = crash_site(cause) if cause else None
            self._on_crash(task.get_name(), type(cause).__name__ if cause else "Returned", where)
        self.failure = self.failure or failure
        self.crashed.set()


class NonLoopbackBindError(HasoError):
    """The settings ask for a listener that is not on loopback: refused, there is no TLS."""


def refuse_public_listener(host: str) -> None:
    """Raise `NonLoopbackBindError` unless `host` is a literal loopback address.

    Repeats the settings model's rule, for settings that were built without validation.
    """
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name, `localhost` included: what it resolves to is not ours to say
        loopback = False
    if not loopback:
        raise NonLoopbackBindError(
            "by design, this server binds to a literal loopback address only"
        )


def uvicorn_config(app: ASGIApp, *, host: str, port: int) -> uvicorn.Config:
    """How uvicorn serves `app`; binds nothing. Raises `NonLoopbackBindError` off loopback.

    One worker, because challenges, taint and rate limits are in-process state, and no logging
    configuration of its own, so its records reach the redacting root logger.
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

    Cancellation waits for uvicorn's exit, which runs the app's shutdown; `on_exit` is called
    before uvicorn waits for open connections. Raises `ServerStartError` if it never served.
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
    # uvicorn exits the process when it cannot start. Caught here, inside its own task: a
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

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        """Capture the exit signals as uvicorn does, and keep it from raising them again."""
        # uvicorn raises every captured signal again once its shutdown is over. Under asyncio.run
        # that kills the process on SIGTERM (no finally, no atexit, so no last span flush) and
        # turns a clean Ctrl-C into a KeyboardInterrupt. Nothing is left for it to raise.
        with super().capture_signals():
            try:
                yield
            finally:
                self._captured_signals.clear()

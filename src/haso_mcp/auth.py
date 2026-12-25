"""Who is calling a mount: static bearer keys, the tools a client gets to see, what may be quoted.

`StaticKeyVerifier` answers the SDK's token check from the client directory; `MountDoor` is what
both MCP servers do alike for every request.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from mcp import types
from mcp.server import Server
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.types import methods as spec
from pydantic import Field

from haso_house.domain import (
    TURN_META_KEY,
    CallContext,
    Client,
    ClientId,
    EntryPoint,
    EntryPointSpec,
    HasoError,
    KeyHash,
    Mount,
    ReasonCode,
    RequestId,
    Scope,
    ToolEnvelope,
    TurnClaims,
    key_hash,
    serves,
    tools_of,
)
from haso_house.ports import (
    CallGuard,
    ClientDirectory,
    Clock,
    IdSource,
    LogEvent,
    MetricName,
    SpanName,
    Telemetry,
    crash_site,
)
from haso_mcp import __version__
from haso_mcp.descriptions import TOOL_DESCRIPTIONS
from haso_mcp.schemas import input_schema

MOUNT_SCOPE: Mapping[Mount, str] = MappingProxyType(
    {mount: f"mount:{mount.value}" for mount in Mount}
)
"""The scope a token needs to get onto a mount. Only `StaticKeyVerifier` grants it, no key file."""

CRASH_TEXT = "The server could not handle this call."
"""All a client is told when a use case raised: never the exception's message."""


class CrashedError(HasoError):
    """A use case raised. It was reported; all that is left is to tell the client, vaguely."""


UNKNOWN = "unknown"
"""What a method or a name outside the closed vocabularies becomes before anything traces it."""

_SPEC_METHODS = spec.SPEC_CLIENT_METHODS | spec.SPEC_CLIENT_NOTIFICATION_METHODS
_SHORT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_TRACE_KEYS = frozenset({"traceparent", "tracestate", "baggage"})
_Ctx = ServerRequestContext[Any, Any]

WITHHELD_KEY = "static-key-withheld"
"""What an `AccessToken` carries in place of the presented key, which nothing needs afterwards."""


class ClientToken(AccessToken):
    """The SDK's token, with the stored hash of the key that opened the door: never the key.

    It is left out of the repr and of every dump, since the SDK keeps the token in the request.
    """

    key: KeyHash = Field(exclude=True, repr=False)


class StaticKeyVerifier:
    """The SDK's `TokenVerifier` for one mount, over this server's own client keys."""

    def __init__(self, clients: ClientDirectory, mount: Mount) -> None:
        self._clients = clients
        self._mount = mount

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the access token of the key's client, or None for an unknown or expired key.

        Its scopes are the client's own, plus the mount's scope when this mount serves the
        client's kind and the client is not suspended.
        """
        client = self._clients.authenticate(token).principal
        if client is None:
            return None
        scopes = [scope.value for scope in Scope if client.has_scope(scope)]
        if serves(self._mount, client.kind) and not client.suspended:
            scopes.append(MOUNT_SCOPE[self._mount])
        return ClientToken(
            token=WITHHELD_KEY, client_id=client.client_id, scopes=scopes, key=key_hash(token)
        )


def visible_tools(client: Client, mount: Mount) -> tuple[EntryPointSpec, ...]:
    """Return the tools of `mount` this client may see and call, in catalogue order.

    Default deny: the mount must serve the client's kind and the client must hold the tool's scope.
    """
    if not serves(mount, client.kind):
        return ()
    return tuple(spec for spec in tools_of(mount) if client.has_scope(spec.scope))


@dataclass(frozen=True, slots=True)
class MountDoor:
    """What every mount does alike for every request. One per server object; no per-call state."""

    mount: Mount
    clients: ClientDirectory
    guard: CallGuard
    clock: Clock
    ids: IdSource
    telemetry: Telemetry
    served: frozenset[EntryPoint] | None = None
    """The tools this server object has a route for; None means all of the mount's catalogue."""
    descriptions: Mapping[EntryPoint, str] = TOOL_DESCRIPTIONS
    """What `tools/list` says each tool is for, to everyone."""
    describe: Callable[[Client], Mapping[EntryPoint, str]] | None = None
    """What `tools/list` says to ONE caller, where that differs by caller (the routines there are
    for it, the scenes it may see); None: `descriptions`, for everyone."""
    offers: Callable[[Client, EntryPoint], bool] | None = None
    """Whether a served tool does anything for ONE caller; one that cannot is neither listed nor
    known to it (`run_routine`, where the caller's own list leaves it no routine). None: it does."""

    def server(self, name: str, call_tool: Any, **handlers: Any) -> Server[Any]:
        """Build the SDK server object of this mount, with this door's middleware outermost.

        `call_tool` is the mount's tool router; `handlers` are any further SDK handlers (the voice
        mount's resources and subscriptions).
        """
        server: Server[Any] = Server(
            name,
            version=__version__,
            on_list_tools=self.list_tools,
            on_call_tool=call_tool,
            **handlers,
        )
        server.middleware.insert(0, self.middleware)  # outermost: ahead of the SDK's own span
        return server

    async def middleware(self, ctx: _Ctx, call_next: CallNext) -> HandlerResult:
        """The outermost middleware: makes the message safe and binds who is calling.

        It stands ahead of the SDK's own span, so a refusal before any handler names its sender.
        """
        client, safe = self.caller(), safe_request(ctx)
        who: dict[str, str] = {}
        if client is not None:
            who = {"client_id": client.client_id, "client_kind": client.kind.value}
        tool = entry_point_named((safe.params or {}).get("name"))
        if safe.method == "tools/call" and tool is not None:
            who["tool"] = tool.value  # a catalogued name only, as `report_denial` binds it
        with self.telemetry.bound(**who):
            return await call_next(safe)

    async def list_tools(self, ctx: _Ctx, params: object) -> types.ListToolsResult:
        """List the tools this caller's key opens, in catalogue order."""
        client = self.caller()
        told = self.descriptions
        if self.describe is not None and client is not None:
            told = self.describe(client)
        tools = [
            types.Tool(
                name=spec.name.value,
                description=told[spec.name],
                input_schema=input_schema(spec.name),
            )
            for spec in self._visible(client)
        ]
        return types.ListToolsResult(tools=tools)

    def caller(self) -> Client | None:
        """The caller as the current clients document has it; its id comes from the key alone."""
        token = get_access_token()
        return None if token is None else self.clients.get(ClientId(token.client_id))

    def open_call(self, ctx: _Ctx, name: str) -> CallContext:
        """The call to the tool of this name, if this caller's key opens it.

        Anything else raises `MCPError` "Unknown tool", so nothing reveals what exists.
        """
        client = self.caller()
        tool = next((s.name for s in self._visible(client) if s.name.value == name), None)
        if client is None or tool is None:
            self.report_denial(entry_point_named(name))
            raise MCPError(types.INVALID_PARAMS, "Unknown tool")
        return self.context(ctx, client, tool)

    def not_offered(self, ctx: _Ctx, name: str) -> CallContext | None:
        """The call to a tool this caller's key opens and which can do nothing for it (`offers`).

        None for any other name. To the caller it is an unknown tool, as `open_call` answers it.
        """
        client, offers = self.caller(), self.offers
        opened = () if client is None else self._opened(client)
        tool = next((spec.name for spec in opened if spec.name.value == name), None)
        if client is None or tool is None or offers is None or offers(client, tool):
            return None
        return self.context(ctx, client, tool)

    def _opened(self, client: Client) -> tuple[EntryPointSpec, ...]:
        """The tools of this server object that the client's key opens."""
        served = self.served
        opened = visible_tools(client, self.mount)
        return tuple(spec for spec in opened if served is None or spec.name in served)

    def _visible(self, client: Client | None) -> tuple[EntryPointSpec, ...]:
        """Those of them that do anything for it: what it is listed, and what it may call."""
        if client is None:
            return ()
        offers, opened = self.offers, self._opened(client)
        return tuple(spec for spec in opened if offers is None or offers(client, spec.name))

    def context(self, ctx: _Ctx, client: Client, tool: EntryPoint) -> CallContext:
        """The call as the use cases see it: the client from the key, the claims from `_meta`."""
        claims = TurnClaims.from_meta((ctx.meta or {}).get(TURN_META_KEY))
        token = get_access_token()
        key = token.key if isinstance(token, ClientToken) else None
        return CallContext(RequestId(self.ids.new_id()), client, tool, claims, key)

    async def run_observed[AnswerT](
        self, call: CallContext, work: Callable[[], Awaitable[tuple[ToolEnvelope, AnswerT]]]
    ) -> AnswerT:
        """Run one call inside its log context and its `tool.call` span.

        If `work` raises, it is reported by class name and code location only and rises as
        `CrashedError`; a call cancelled before its answer is reported as abandoned.
        """
        with self.telemetry.bound(request_id=call.request_id, tool=call.tool.value):
            try:
                with self.telemetry.span(SpanName.TOOL_CALL) as span:
                    envelope, answer = await work()
                    span.set(status=envelope.status, reason=envelope.reason)
                    return answer
            except asyncio.CancelledError:
                self.telemetry.event(LogEvent.TOOL_CALL_ABANDONED)
                raise
            except Exception as error:
                self.telemetry.event(
                    LogEvent.TOOL_CALL_CRASHED,
                    error_type=type(error).__name__,
                    where=crash_site(error),
                )
                raise CrashedError from None

    async def charge_and_conclude(
        self, call: CallContext, reason: ReasonCode, started: float
    ) -> ToolEnvelope:
        """Admit (charge), then conclude (audit) a call that reaches no use case."""
        refusal = self.guard.admit(call)
        if refusal is None:
            refusal = ToolEnvelope.because(reason)
        return await self.guard.conclude(call, refusal, started)

    def report_denial(self, tool: EntryPoint | None) -> None:
        """Report a call to something this caller's key does not open, never what a client typed."""
        context = {"request_id": self.ids.new_id()}
        if tool is not None:
            context["tool"] = tool.value
        with self.telemetry.bound(**context):
            self.telemetry.event(LogEvent.TOOL_CALL_DENIED, mount=self.mount)
            self.telemetry.count(MetricName.TOOL_DENIALS, mount=self.mount)


def crash_result() -> types.CallToolResult:
    """The one protocol error a tool call can end in: a use case raised."""
    return types.CallToolResult(content=[types.TextContent(text=CRASH_TEXT)], is_error=True)


def entry_point_named(name: object) -> EntryPoint | None:
    """The entry point a client named, if a catalogue holds one: anything else is client text."""
    return EntryPoint(name) if isinstance(name, str) and name in EntryPoint else None


def safe_request(ctx: _Ctx) -> _Ctx:
    """The message with nothing a client invented where the SDK's span or logs would quote it.

    An undefined method or uncatalogued name becomes `UNKNOWN`, an over-long request id is
    withheld and the W3C trace keys are dropped. Non-object arguments become an object no schema
    accepts, so our parser charges, audits and answers the call instead of the SDK's refusing it.
    """
    method = ctx.method if ctx.method in _SPEC_METHODS else UNKNOWN
    params = dict(ctx.params or {})
    names_something = method == "tools/call" or "name" in params
    if names_something and entry_point_named(params.get("name")) is None:
        params["name"] = UNKNOWN
    raw = params.get("arguments")
    if method == "tools/call" and raw is not None and not isinstance(raw, Mapping):
        params["arguments"] = {"not_an_object": True}
    request_id = ctx.request_id
    if isinstance(request_id, str) and not _SHORT_ID.fullmatch(request_id):
        request_id = None
    meta = ctx.meta
    if meta:
        meta = {key: value for key, value in meta.items() if key not in _TRACE_KEYS}
    return dataclasses.replace(
        ctx, method=method, params=params or ctx.params, request_id=request_id, meta=meta
    )

"""Who is calling a mount: static bearer keys, the tools a client gets to see, what may be quoted.

The SDK asks a `TokenVerifier` what a presented bearer token is worth. Here the token is one of
this server's own API keys, and the answer comes from the `ClientDirectory`, which hashes the key
and compares it in constant time with every stored hash. The principal is the client id.

Two HTTP answers follow from what the verifier returns. No usable key means no token, which the
SDK answers 401. A usable key on a mount that does not serve its client gets a token WITHOUT that
mount's scope, which the SDK (told to require it) answers 403. Every 401 and 403 is classified,
logged and audited in one place, the gate, so the verifier logs nothing.

`MountDoor` is what both MCP servers do alike once a request is in: find the caller in the CURRENT
clients document, list the tools its key opens and open a call to one (default deny, reported as
`tool.call.denied`), run the call inside its `tool.call` span (a crash is `tool.call.crashed`),
charge and conclude a call that reaches no use case, and make every message safe before the SDK's
own span quotes it.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from mcp import types
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.types import methods as spec

from haso_house.domain import (
    TURN_META_KEY,
    CallContext,
    Client,
    ClientId,
    EntryPoint,
    EntryPointSpec,
    HasoError,
    Mount,
    ReasonCode,
    RequestId,
    Scope,
    ToolEnvelope,
    TurnClaims,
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
)
from haso_mcp.schemas import TOOL_DESCRIPTIONS, input_schema

MOUNT_SCOPE: Mapping[Mount, str] = MappingProxyType(
    {mount: f"mount:{mount.value}" for mount in Mount}
)
"""The scope a token must carry to be let onto a mount at all.

A server passes `MOUNT_SCOPE[mount]` to the SDK as its one required scope. It is not a scope of
clients.yaml and no key can be configured to hold it: only `StaticKeyVerifier` grants it.
"""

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
"""What an `AccessToken` carries in place of the presented key.

The SDK keeps the token object in the request context, where a handler, a `repr` or a debugger
can reach it. Nothing needs the key after verification, so it stops here.
"""


class StaticKeyVerifier:
    """The SDK's `TokenVerifier` for one mount, over this server's own client keys."""

    def __init__(self, clients: ClientDirectory, mount: Mount) -> None:
        self._clients = clients
        self._mount = mount

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the access token of the key's client, or None for an unknown or expired key.

        The token's scopes are the client's own, plus the mount's scope when this mount serves
        the client's kind and the client is not suspended. A suspended client holds no scope.
        """
        client = self._clients.authenticate(token).principal
        if client is None:
            return None
        scopes = [scope.value for scope in Scope if client.has_scope(scope)]
        if serves(self._mount, client.kind) and not client.suspended:
            scopes.append(MOUNT_SCOPE[self._mount])
        return AccessToken(token=WITHHELD_KEY, client_id=client.client_id, scopes=scopes)


def visible_tools(client: Client, mount: Mount) -> tuple[EntryPointSpec, ...]:
    """Return the tools of `mount` this client may see and call, in catalogue order.

    Default deny: a tool is visible only when the mount serves the client's kind and the client
    holds the tool's scope. Anything else is left out of the list and answered "unknown tool", so
    that its existence is not revealed. The use cases check scope again on every call.
    """
    if not serves(mount, client.kind):
        return ()
    return tuple(spec for spec in tools_of(mount) if client.has_scope(spec.scope))


@dataclass(frozen=True, slots=True)
class MountDoor:
    """What both mounts do alike for every request. One per server object; no per-call state."""

    mount: Mount
    clients: ClientDirectory
    guard: CallGuard
    clock: Clock
    ids: IdSource
    telemetry: Telemetry

    async def middleware(self, ctx: _Ctx, call_next: CallNext) -> HandlerResult:
        """The outermost middleware: ahead of the SDK's own span and of any state boundary.

        Every message is made safe first (`safe_request`). And WHO is calling is bound here and
        nowhere else, so that whatever is refused before a handler runs is reported with its sender.
        """
        client = self.caller()
        who: dict[str, str] = {}
        if client is not None:
            who = {"client_id": client.client_id, "client_kind": client.kind.value}
        with self.telemetry.bound(**who):
            return await call_next(safe_request(ctx))

    async def list_tools(self, ctx: _Ctx, params: object) -> types.ListToolsResult:
        """List the tools THIS caller's key opens, in catalogue order. Nobody else's exist."""
        client = self.caller()
        specs = visible_tools(client, self.mount) if client is not None else ()
        tools = [
            types.Tool(
                name=spec.name.value,
                description=TOOL_DESCRIPTIONS[spec.name],
                input_schema=input_schema(spec.name),
            )
            for spec in specs
        ]
        return types.ListToolsResult(tools=tools)

    def caller(self) -> Client | None:
        """The caller as the CURRENT clients document has it; its id comes from the key alone."""
        token = get_access_token()
        return None if token is None else self.clients.get(ClientId(token.client_id))

    def open_call(self, ctx: _Ctx, name: str) -> CallContext:
        """The call to the tool of this name, if THIS caller's key opens it. The default: deny.

        No caller, a tool of the other mount, a scope the key lacks and a name no catalogue holds
        are one case: reported, and answered "Unknown tool" so that nothing reveals what exists.
        """
        client = self.caller()
        specs = visible_tools(client, self.mount) if client is not None else ()
        tool = next((spec.name for spec in specs if spec.name.value == name), None)
        if client is None or tool is None:
            self.report_denial(entry_point_named(name))
            raise MCPError(types.INVALID_PARAMS, "Unknown tool")
        return self.context(ctx, client, tool)

    def context(self, ctx: _Ctx, client: Client, tool: EntryPoint) -> CallContext:
        """The call as the use cases see it: the client from the KEY, the claims from `_meta`."""
        claims = TurnClaims.from_meta((ctx.meta or {}).get(TURN_META_KEY))
        return CallContext(RequestId(self.ids.new_id()), client, tool, claims, self.clock.now())

    async def run_observed[AnswerT](
        self, call: CallContext, work: Callable[[], Awaitable[tuple[ToolEnvelope, AnswerT]]]
    ) -> AnswerT:
        """Run one call inside its log context (`middleware` bound the caller) and `tool.call` span.

        A use case that raises has a bug. It is reported with the CLASS name only (a message may
        quote a client or a third party, so it reaches nobody) and rises as `CrashedError`.
        """
        with self.telemetry.bound(request_id=call.request_id, tool=call.tool.value):
            try:
                with self.telemetry.span(SpanName.TOOL_CALL) as span:
                    envelope, answer = await work()
                    span.set(status=envelope.status, reason=envelope.reason)
                    return answer
            except Exception as error:
                self.telemetry.event(LogEvent.TOOL_CALL_CRASHED, error_type=type(error).__name__)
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
        """Report a call to something this caller's key does not open.

        `tool` is an entry point or nothing: what a client typed is never bound or logged.
        """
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
    """The message with nothing a client invented where the SDK would quote it.

    The SDK names its span `<method> <params.name>` and tags it with the request id for EVERY
    message, before it validates anything; its listen handler logs that id. So a method the
    protocol does not define and a name no catalogue holds become `UNKNOWN` (and are turned
    away as such), and an id that is neither a number nor a short token is withheld: the
    answer still carries it, only a listen stream cannot be opened under it.

    Arguments of a `tools/call` that are not an object become an object no schema accepts
    (every schema is closed), so the call is charged, audited and answered `invalid_arguments`
    by OUR parser, instead of being turned away for free by the SDK's.

    The SDK also parents its span on `_meta.traceparent` and carries `tracestate` onto every
    span of the call, so the W3C trace keys are dropped: a trace id is the server's to choose.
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

"""The MCP server for `/operator/mcp`: read-only diagnostics for a person's tooling.

A SEPARATE server object from the voice mount, with a disjoint tool registry. Its object graph
holds the operator and explain use cases and nothing else: no actuating use case, no executor, no
confirmation round, no resource and no listen stream, so a stolen or manipulated operator key has
nothing here that could change the house.

Like the voice mount it is built on the SDK's low-level `Server`, so that `tools/list` and
`tools/call` are OURS: per-caller visibility with default deny on both, the `CallContext` built
from the KEY, arguments validated by `haso_mcp.arguments`, every answer a `ToolEnvelope`. Its
one middleware, `_OperatorMount.enter`, stands ahead of the SDK's own span: nothing a client
invented reaches that span or the SDK's logs, and WHO is calling is bound for everything
below. The two mounts are sibling layers and share no code; everything SDK-shaped about this
one stays here.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.context import CallNext, HandlerResult
from mcp.shared.exceptions import MCPError
from mcp.types import methods as spec

from haso_house.domain.clients import Client
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint, Mount
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, RequestId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TURN_META_KEY, TurnClaims
from haso_house.ports.admission import CallGuard
from haso_house.ports.application import ExplainUseCase, OperatorUseCase
from haso_house.ports.client_state import ClientDirectory
from haso_house.ports.clock import Clock
from haso_house.ports.ids import IdSource
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_mcp import __version__, arguments
from haso_mcp.auth import visible_tools
from haso_mcp.envelope import to_call_result
from haso_mcp.schemas import TOOL_DESCRIPTIONS, input_schema

MOUNT = Mount.OPERATOR
SERVER_NAME = "haso-operator"

CRASH_TEXT = "The server could not handle this call."
"""All a client is told when a use case raised: never the exception's message."""

UNKNOWN = "unknown"
"""What a method or a name outside the closed vocabularies becomes before anything traces it."""

_SPEC_METHODS = spec.SPEC_CLIENT_METHODS | spec.SPEC_CLIENT_NOTIFICATION_METHODS
_SHORT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_Ctx = ServerRequestContext[Any, Any]
_Prepared = Callable[[CallContext], Awaitable[ToolEnvelope]]
_Route = Callable[[Mapping[str, object]], _Prepared]


@dataclass(frozen=True, slots=True)
class OperatorServices:
    """The driving ports behind the operator mount. None can act, none holds a credential."""

    operator: OperatorUseCase
    explain: ExplainUseCase
    guard: CallGuard
    clients: ClientDirectory


def build_operator_server(
    services: OperatorServices, clock: Clock, ids: IdSource, telemetry: Telemetry
) -> Server[Any]:
    """Build the server object of the operator mount. Build a fresh one per ASGI app.

    Args:
        services: The two read-only use cases, the call guard and the client directory.
        clock: Stamps `received_at` and times the calls this module concludes itself.
        ids: Where request ids come from.
        telemetry: The log context, the `tool.call` span and this package's events.
    """
    mount = _OperatorMount(services, _routes(services), clock, ids, telemetry)
    server: Server[Any] = Server(
        SERVER_NAME,
        version=__version__,
        on_list_tools=mount.list_tools,
        on_call_tool=mount.call_tool,
    )
    server.middleware.insert(0, mount.enter)  # outermost: ahead of the SDK's own span
    return server


def _route[RequestT](
    parse: Callable[[Mapping[str, object]], RequestT],
    call: Callable[[CallContext, RequestT], Awaitable[ToolEnvelope]],
) -> _Route:
    """Pair a tool's parser with its use case.

    Parsing runs first and ALONE: only an `InvalidValueError` from the ARGUMENTS is the client's
    mistake. One that comes out of a use case is a bug, and is reported as one.
    """

    def prepare(raw: Mapping[str, object]) -> _Prepared:
        request = parse(raw)
        return lambda ctx: call(ctx, request)

    return prepare


def _routes(services: OperatorServices) -> Mapping[EntryPoint, _Route]:
    operator, parse = services.operator, arguments
    return {
        EntryPoint.REGISTRY_LIST: _route(parse.parse_registry_list, operator.registry_list),
        EntryPoint.ENTITY_GET: _route(parse.parse_entity_get, operator.entity_get),
        EntryPoint.HISTORY: _route(parse.parse_history, operator.history),
        EntryPoint.LOGBOOK: _route(parse.parse_history, operator.logbook),
        EntryPoint.SYSTEM_LOG: _route(parse.parse_tail, operator.system_log),
        EntryPoint.AUDIT_TAIL: _route(parse.parse_tail, operator.audit_tail),
        EntryPoint.POLICY_EXPLAIN: _route(parse.parse_policy_explain, services.explain.explain),
    }


@dataclass(frozen=True, slots=True)
class _OperatorMount:
    """The request handlers of the operator mount. One per server; holds no per-call state."""

    services: OperatorServices
    routes: Mapping[EntryPoint, _Route]
    clock: Clock
    ids: IdSource
    telemetry: Telemetry

    async def enter(self, ctx: _Ctx, call_next: CallNext) -> HandlerResult:
        """The outermost middleware: ahead of the SDK's own span.

        Every message is made safe first (`_safe_request`). And WHO is calling is bound here
        and nowhere else.
        """
        ctx = _safe_request(ctx)
        client = self._caller()
        who: dict[str, str] = {}
        if client is not None:
            who = {"client_id": client.client_id, "client_kind": client.kind.value}
        with self.telemetry.bound(**who):
            return await call_next(ctx)

    async def list_tools(self, ctx: _Ctx, params: object) -> types.ListToolsResult:
        """List the tools THIS caller's key opens, in catalogue order. Nobody else's exist."""
        client = self._caller()
        specs = visible_tools(client, MOUNT) if client is not None else ()
        tools = [
            types.Tool(
                name=spec.name.value,
                description=TOOL_DESCRIPTIONS[spec.name],
                input_schema=input_schema(spec.name),
            )
            for spec in specs
        ]
        return types.ListToolsResult(tools=tools)

    async def call_tool(
        self, ctx: _Ctx, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        """Answer one tool call with its envelope, or with "unknown tool"."""
        started = self.clock.monotonic()
        client = self._caller()
        tool = _visible(client, params.name)
        if client is None or tool is None:
            self._deny(_named(params.name))
            raise MCPError(types.INVALID_PARAMS, "Unknown tool")
        claims = TurnClaims.from_meta((ctx.meta or {}).get(TURN_META_KEY))
        request_id = RequestId(self.ids.new_id())
        call = CallContext(request_id, client, tool, claims, self.clock.now())
        with self.telemetry.bound(request_id=request_id, tool=tool.value):
            try:
                with self.telemetry.span(SpanName.TOOL_CALL) as span:
                    envelope = await self._envelope(call, params.arguments or {}, started)
                    span.set(status=envelope.status, reason=envelope.reason)
                    return to_call_result(envelope)
            except Exception as error:
                # A bug. The CLASS name only: a message may quote a client or a third party,
                # so it reaches neither the client nor a log.
                self.telemetry.event(LogEvent.TOOL_CALL_CRASHED, error_type=type(error).__name__)
                crash = types.TextContent(text=CRASH_TEXT)
                return types.CallToolResult(content=[crash], is_error=True)

    def _caller(self) -> Client | None:
        """The caller as the CURRENT clients document has it; its id comes from the key alone."""
        token = get_access_token()
        return None if token is None else self.services.clients.get(ClientId(token.client_id))

    def _deny(self, tool: EntryPoint | None) -> None:
        """Report a call to a tool this caller's key does not open.

        `tool` is an entry point or nothing: what a client typed is never bound or logged.
        """
        context = {"request_id": self.ids.new_id()}
        if tool is not None:
            context["tool"] = tool.value
        with self.telemetry.bound(**context):
            self.telemetry.event(LogEvent.TOOL_CALL_DENIED, mount=MOUNT)
            self.telemetry.count(MetricName.TOOL_DENIALS, mount=MOUNT)

    async def _envelope(
        self, call: CallContext, raw: Mapping[str, object], started: float
    ) -> ToolEnvelope:
        try:
            run = self.routes[call.tool](raw)
        except InvalidValueError:
            # Invalid arguments are OURS to answer. The call still costs a token (admit) and is
            # still audited (conclude); the parser's text is dropped, so no value is repeated.
            refusal = self.services.guard.admit(call)
            if refusal is None:
                refusal = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
            return await self.services.guard.conclude(call, refusal, started)
        return await run(call)


def _visible(client: Client | None, name: str) -> EntryPoint | None:
    """The tool of this name as THIS caller may see it. None is the default: deny."""
    specs = visible_tools(client, MOUNT) if client is not None else ()
    return next((spec.name for spec in specs if spec.name.value == name), None)


def _named(name: object) -> EntryPoint | None:
    """The entry point a client named, if a catalogue holds one: anything else is client text."""
    return EntryPoint(name) if isinstance(name, str) and name in EntryPoint else None


def _safe_request(ctx: _Ctx) -> _Ctx:
    """The message with nothing a client invented where the SDK would quote it.

    The SDK names its span `<method> <params.name>` and tags it with the request id for EVERY
    message, before it validates anything. So a method the protocol does not define and a name
    no catalogue holds become `UNKNOWN` (and are turned away as such), and an id that is
    neither a number nor a short token is withheld: the answer still carries it.

    Arguments of a `tools/call` that are not an object become an object no schema accepts
    (every schema is closed), so the call is charged, audited and answered `invalid_arguments`
    by OUR parser, instead of being turned away for free by the SDK's.
    """
    method = ctx.method if ctx.method in _SPEC_METHODS else UNKNOWN
    params = dict(ctx.params or {})
    if (method == "tools/call" or "name" in params) and _named(params.get("name")) is None:
        params["name"] = UNKNOWN
    raw = params.get("arguments")
    if method == "tools/call" and raw is not None and not isinstance(raw, Mapping):
        params["arguments"] = {"not_an_object": True}
    request_id = ctx.request_id
    if isinstance(request_id, str) and not _SHORT_ID.fullmatch(request_id):
        request_id = None
    return dataclasses.replace(
        ctx, method=method, params=params or ctx.params, request_id=request_id
    )

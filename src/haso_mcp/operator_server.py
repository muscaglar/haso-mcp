"""The MCP server for `/operator/mcp`: read-only diagnostics for a person's tooling.

A separate server object from the voice mount: its object graph holds nothing that can act.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext

from haso_house.domain import (
    CallContext,
    EntryPoint,
    InvalidValueError,
    Mount,
    ReasonCode,
    ToolEnvelope,
)
from haso_house.ports import (
    CallGuard,
    ClientDirectory,
    Clock,
    ExplainUseCase,
    IdSource,
    OperatorUseCase,
    Telemetry,
)
from haso_mcp import __version__, arguments
from haso_mcp.auth import CrashedError, MountDoor, crash_result
from haso_mcp.envelope import to_call_result

MOUNT = Mount.OPERATOR
SERVER_NAME = "haso-operator"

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
    """Build the server object of the operator mount. Build a fresh one per ASGI app."""
    door = MountDoor(MOUNT, services.clients, services.guard, clock, ids, telemetry)
    mount = _OperatorMount(services, _routes(services), door)
    server: Server[Any] = Server(
        SERVER_NAME,
        version=__version__,
        on_list_tools=door.list_tools,
        on_call_tool=mount.call_tool,
    )
    server.middleware.insert(0, door.middleware)  # outermost: ahead of the SDK's own span
    return server


def _route[RequestT](
    parse: Callable[[Mapping[str, object]], RequestT],
    call: Callable[[CallContext, RequestT], Awaitable[ToolEnvelope]],
) -> _Route:
    """Pair a tool's parser with its use case.

    Parsing runs first and alone, so only an `InvalidValueError` from the arguments counts as the
    client's mistake; one raised by a use case is a bug.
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
    door: MountDoor

    async def call_tool(
        self, ctx: _Ctx, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        """Answer one tool call with its envelope, or with "unknown tool"."""
        door = self.door
        started = door.clock.monotonic()
        call = door.open_call(ctx, params.name)

        async def work() -> tuple[ToolEnvelope, types.CallToolResult]:
            envelope = await self._envelope(call, params.arguments or {}, started)
            return envelope, to_call_result(envelope)

        try:
            return await door.run_observed(call, work)
        except CrashedError:
            return crash_result()

    async def _envelope(
        self, call: CallContext, raw: Mapping[str, object], started: float
    ) -> ToolEnvelope:
        try:
            run = self.routes[call.tool](raw)
        except InvalidValueError:
            # Invalid arguments are ours to answer. The call still costs a token (admit) and is
            # still audited (conclude); the parser's text is dropped, so no value is repeated.
            return await self.door.charge_and_conclude(call, ReasonCode.INVALID_ARGUMENTS, started)
        return await run(call)

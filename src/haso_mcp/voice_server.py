"""The MCP server for `/voice/mcp`: a voice node's tools, its four resources and its outbox cue.

Built on the SDK's low-level `Server`, because the handlers have to be OURS: the high-level server
cannot publish an explicit input schema, and it validates and echoes arguments before a handler
runs. Here `tools/list` and `tools/call` decide per caller what exists (default deny on both),
build the `CallContext` from the KEY, parse arguments with `haso_mcp.arguments`, call one driving
port and answer with the `ToolEnvelope` or a confirmation round. The module holds no house logic
and can reach Home Assistant only through the ports in `VoiceServices`.

Three middlewares stand around the handlers, outermost first: `MountDoor.middleware` (nothing a
client invented reaches the SDK's span or its logs; WHO is calling is bound for everything
below), the SDK's own OpenTelemetry span, and the confirmation-state boundary, which the
low-level server does not install by itself.

The operator mount is a separate module and a separate server object. The two are sibling layers:
what they do alike (who is calling, what that key may see) is `haso_mcp.auth.MountDoor`.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ResourceUpdated
from mcp.shared.exceptions import MCPError

from haso_house.domain import (
    ENTRY_POINTS,
    OUTBOX_URI_PREFIX,
    CallContext,
    Client,
    ClientId,
    ConfirmationRound,
    ContextDocument,
    EntryPoint,
    HasoError,
    InvalidValueError,
    Mount,
    ReasonCode,
    ToolEnvelope,
    ToolOutcome,
    serves,
)
from haso_house.ports import (
    CallGuard,
    ClientDirectory,
    Clock,
    ControlUseCase,
    FastPathUseCase,
    IdSource,
    LogEvent,
    NodeUseCase,
    ReadUseCase,
    ResourceRefusedError,
    Telemetry,
)
from haso_mcp import __version__, arguments
from haso_mcp.auth import CrashedError, MountDoor, crash_result
from haso_mcp.confirmation import read_round, state_boundary, to_input_required
from haso_mcp.envelope import to_call_result

MOUNT = Mount.VOICE
SERVER_NAME = "haso-voice"
"""The server's name, and the audience its confirmation states are sealed for."""

MAX_STREAMS_PER_NODE = 2
"""Open cue streams per node: the one it uses, and one it has not yet noticed it lost."""

_ABOUT: Mapping[ContextDocument, str] = {
    ContextDocument.PERSONA: "How the assistant should sound (owner-written).",
    ContextDocument.HOUSE_MAP: "The caller's area and the entities it may read.",
    ContextDocument.QUIRKS: "Owner-written notes on devices that behave oddly.",
}
_Ctx = ServerRequestContext[Any, Any]
_ToolAnswer = types.CallToolResult | types.InputRequiredResult
_Prepared = Callable[[CallContext, ConfirmationRound], Awaitable[ToolOutcome]]
_Route = Callable[[Mapping[str, object]], _Prepared]


class UnanswerableConfirmationError(HasoError):
    """A use case asked for a confirmation over a protocol era that cannot carry one: a bug."""


@dataclass(frozen=True, slots=True)
class VoiceServices:
    """The driving ports behind the voice mount. None of them can hand out a credential."""

    control: ControlUseCase
    fast_path: FastPathUseCase
    reads: ReadUseCase
    node: NodeUseCase
    guard: CallGuard
    clients: ClientDirectory


class BusOutboxCue:
    """`OutboxCue` over the SDK's subscription bus: a payload-free "read your outbox again".

    The composition root builds ONE cue and gives it to the announcement use case AND to
    `build_voice_server`. It calls `end_streams` after every reload of the clients document,
    and `close` at shutdown BEFORE the HTTP server stops: an open listen stream otherwise holds
    the shutdown until it times out.
    """

    def __init__(self) -> None:
        self._bus = InMemorySubscriptionBus()
        self._streams = ListenHandler(self._bus)
        self._open: Counter[ClientId] = Counter()
        self._closed = False

    async def cue(self, outbox_uri: str) -> None:
        """Tell whoever listens for `outbox_uri` to fetch it again.

        Never raises and needs no time limit: the in-memory bus isolates its listeners from one
        another and never makes a publisher wait for a slow stream.
        """
        await self._bus.publish(ResourceUpdated(uri=outbox_uri))

    async def serve(
        self, node: ClientId, ctx: _Ctx, params: types.SubscriptionsListenRequestParams
    ) -> types.SubscriptionsListenResult:
        """Serve one cue stream of `node` until it ends. The caller has checked who `node` is.

        A node over its own cap is refused, so one key cannot take the streams of the others.
        Once the cue is closed nobody is served: a node that listens again during shutdown
        would hold it up.
        """
        if self._closed:
            raise MCPError(types.METHOD_NOT_FOUND, "Method not found")
        if self._open[node] >= MAX_STREAMS_PER_NODE:
            raise MCPError(types.INTERNAL_ERROR, "Subscription limit reached")
        self._open[node] += 1
        try:
            return await self._streams(ctx, params)
        finally:
            self._open[node] -= 1

    def end_streams(self) -> None:
        """End every open stream gracefully.

        A node that is still welcome listens again and is checked again; one that was revoked
        or suspended in the meantime is refused.
        """
        self._streams.close()

    def close(self) -> None:
        """End every open stream and serve no new one: the server is shutting down."""
        self._closed = True
        self.end_streams()


def build_voice_server(
    services: VoiceServices,
    clock: Clock,
    ids: IdSource,
    telemetry: Telemetry,
    *,
    cue: BusOutboxCue,
    state_keys: Sequence[str] | None = None,
) -> Server[Any]:
    """Build the server object of the voice mount. Build a fresh one per ASGI app.

    Args:
        services: The driving ports, the call guard and the client directory.
        clock: Stamps `received_at` and times the calls this module concludes itself.
        ids: Where request ids come from.
        telemetry: The log context, the `tool.call` span and this package's three events.
        cue: The SAME cue the announcement use case was given. Required, because a server
            that served another one would acknowledge streams nobody ever cues or closes.
        state_keys: The key ring confirmation states are sealed with, as
            `haso_mcp.confirmation.state_security` takes it. The SDK refuses a bad ring with
            `ValueError`.
    """
    door = MountDoor(MOUNT, services.clients, services.guard, clock, ids, telemetry)
    mount = _VoiceMount(services, _routes(services), door, cue)
    server: Server[Any] = Server(
        SERVER_NAME,
        version=__version__,
        on_list_tools=door.list_tools,
        on_call_tool=mount.call_tool,
        on_list_resources=mount.list_resources,
        on_read_resource=mount.read_resource,
        on_subscriptions_listen=mount.listen,
    )
    # Outermost first: ours, the SDK's own span, the state boundary. Without the boundary a
    # handler would see, and trust, whatever `requestState` a client cared to send.
    server.middleware.insert(0, door.middleware)
    server.middleware.append(state_boundary(telemetry, audience=server.name, keys=state_keys))
    return server


def _route[RequestT](
    parse: Callable[[Mapping[str, object]], RequestT],
    call: Callable[[CallContext, RequestT, ConfirmationRound], Awaitable[ToolOutcome]],
) -> _Route:
    """Pair a tool's parser with its use case.

    Parsing runs first and ALONE: only an `InvalidValueError` from the ARGUMENTS is the client's
    mistake. One that comes out of a use case is a bug, and is reported as one.
    """

    def prepare(raw: Mapping[str, object]) -> _Prepared:
        request = parse(raw)
        return lambda ctx, confirmation: call(ctx, request, confirmation)

    return prepare


def _routes(services: VoiceServices) -> Mapping[EntryPoint, _Route]:
    control, reads, node = services.control, services.reads, services.node
    parse = arguments
    return {
        EntryPoint.HANDLE_UTTERANCE: _route(
            parse.parse_handle_utterance, services.fast_path.handle_utterance
        ),
        EntryPoint.ACT: _route(parse.parse_act, control.act),
        EntryPoint.RUN_ROUTINE: _route(parse.parse_run_routine, control.run_routine),
        EntryPoint.FIND: _route(parse.parse_find, lambda ctx, r, _: reads.find(ctx, r)),
        EntryPoint.QUERY: _route(parse.parse_query, lambda ctx, r, _: reads.query(ctx, r)),
        EntryPoint.NODE_HELLO: _route(parse.parse_node_hello, lambda ctx, r, _: node.hello(ctx, r)),
        EntryPoint.OUTBOX_ACK: _route(
            parse.parse_outbox_ack, lambda ctx, r, _: node.acknowledge(ctx, r)
        ),
    }


@dataclass(frozen=True, slots=True)
class _VoiceMount:
    """The request handlers of the voice mount. One per server object; holds no per-call state."""

    services: VoiceServices
    routes: Mapping[EntryPoint, _Route]
    door: MountDoor
    cue: BusOutboxCue

    async def call_tool(self, ctx: _Ctx, params: types.CallToolRequestParams) -> _ToolAnswer:
        """Answer one tool call: an envelope, a confirmation round, or "unknown tool"."""
        started = self.door.clock.monotonic()
        call = self.door.open_call(ctx, params.name)
        # A state the seal let through but that this server did not write rises from here to
        # the state boundary, which reports it and answers like a forged one. No use case runs.
        confirmation = read_round(
            ctx.protocol_version, params.request_state, params.input_responses
        )

        async def work() -> tuple[ToolEnvelope, _ToolAnswer]:
            outcome = await self._outcome(call, params.arguments or {}, confirmation, started)
            if isinstance(outcome, ToolEnvelope):
                return outcome, to_call_result(outcome)
            if not confirmation.supported:
                raise UnanswerableConfirmationError("a confirmation round needs the modern era")
            asked = outcome.challenge.binding.kind
            self.door.telemetry.event(LogEvent.CONFIRMATION_REQUESTED, kind=asked)
            return outcome.envelope, to_input_required(outcome)

        try:
            return await self.door.run_observed(call, work)
        except CrashedError:
            return crash_result()

    async def list_resources(self, ctx: _Ctx, params: object) -> types.ListResourcesResult:
        """List the context documents, for a key that may read them. No outbox is ever listed."""
        client = self.door.caller()
        if client is None or not _opens(client, EntryPoint.RESOURCE_CONTEXT):
            return types.ListResourcesResult(resources=[])
        resources = [
            types.Resource(uri=document.value, name=document.name.lower(), description=about)
            for document, about in _ABOUT.items()
        ]
        return types.ListResourcesResult(resources=resources)

    async def read_resource(
        self, ctx: _Ctx, params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        """Serve one resource. EVERY refusal is the same "Unknown resource", on purpose."""
        started = self.door.clock.monotonic()
        client = self.door.caller()
        outbox = params.uri.startswith(OUTBOX_URI_PREFIX)
        tool = EntryPoint.RESOURCE_OUTBOX if outbox else EntryPoint.RESOURCE_CONTEXT
        if client is None:
            self.door.report_denial(tool)
            raise _unknown_resource()
        call = self.door.context(ctx, client, tool)

        async def work() -> tuple[ToolEnvelope, types.TextResourceContents | None]:
            try:
                return ToolEnvelope.ok(), await self._contents(call, params.uri, started)
            except ResourceRefusedError as refusal:
                return ToolEnvelope.because(refusal.reason), None

        try:
            contents = await self.door.run_observed(call, work)
        except CrashedError:
            raise MCPError(types.INTERNAL_ERROR, "Internal error") from None
        if contents is None:
            raise _unknown_resource()
        return types.ReadResourceResult(contents=[contents])

    async def listen(
        self, ctx: _Ctx, params: types.SubscriptionsListenRequestParams
    ) -> types.SubscriptionsListenResult:
        """Open a cue stream, for a node that has an outbox. Nobody else has a use for one."""
        client = self.door.caller()
        if client is None or not _opens(client, EntryPoint.RESOURCE_OUTBOX):
            self.door.report_denial(EntryPoint.RESOURCE_OUTBOX)
            raise MCPError(types.METHOD_NOT_FOUND, "Method not found")
        return await self.cue.serve(client.client_id, ctx, params)

    async def _outcome(
        self,
        call: CallContext,
        raw: Mapping[str, object],
        confirmation: ConfirmationRound,
        started: float,
    ) -> ToolOutcome:
        try:
            run = self.routes[call.tool](raw)
        except InvalidValueError:
            # Invalid arguments are OURS to answer. The call still costs a token and is still
            # audited; the parser's text is dropped, so no value is ever repeated.
            return await self.door.charge_and_conclude(call, ReasonCode.INVALID_ARGUMENTS, started)
        return await run(call, confirmation)

    async def _contents(
        self, call: CallContext, uri: str, started: float
    ) -> types.TextResourceContents:
        if not _opens(call.client, call.tool):
            # Default deny, here as for tools: the use case would refuse too, and is not asked.
            reason = ReasonCode.SCOPE_MISSING
        elif call.tool is EntryPoint.RESOURCE_OUTBOX:
            items = await self.services.node.read_outbox(call, uri)
            page = json.dumps({"items": [item.to_wire() for item in items]}, ensure_ascii=False)
            return types.TextResourceContents(uri=uri, mime_type="application/json", text=page)
        elif uri in ContextDocument:
            text = await self.services.reads.context_document(call, ContextDocument(uri))
            return types.TextResourceContents(uri=uri, mime_type="text/plain", text=text)
        else:
            reason = ReasonCode.OUT_OF_SCOPE  # no such resource
        # Neither is free: the read costs a token and is audited like any other call.
        refusal = await self.door.charge_and_conclude(call, reason, started)
        raise ResourceRefusedError(refusal.reason or reason)


def _opens(client: Client, entry: EntryPoint) -> bool:
    """Whether the client's key opens this entry point: its kind on this mount, and its scope."""
    spec = ENTRY_POINTS[entry]
    return serves(spec.mount, client.kind) and client.has_scope(spec.scope)


def _unknown_resource() -> MCPError:
    """The one answer to every refused read: no `data`, and the URI is not repeated."""
    return MCPError(types.INVALID_PARAMS, "Unknown resource")

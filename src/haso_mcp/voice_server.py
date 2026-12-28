"""The MCP server for `/voice/mcp`: a voice node's tools, its five resources and its outbox cue.

Built on the SDK's low-level `Server`, because the high-level one cannot publish an explicit
input schema and echoes arguments before a handler runs.
"""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.subscriptions import (
    InMemorySubscriptionBus,
    ListenHandler,
    ResourceUpdated,
    ToolsListChanged,
)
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
    Routine,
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
    LocationUseCase,
    LogEvent,
    NodeUseCase,
    ReadUseCase,
    ResourceRefusedError,
    SceneUseCase,
    Telemetry,
    WeatherUseCase,
)
from haso_mcp import arguments
from haso_mcp.auth import CrashedError, MountDoor, crash_result
from haso_mcp.confirmation import read_round, state_boundary, to_input_required
from haso_mcp.descriptions import tool_descriptions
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
    ContextDocument.VOCABULARY: (
        "Names the caller is likely to say, one per line, most likely first: a spelling aid for"
        " speech to text."
    ),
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
    weather: WeatherUseCase | None = None
    """None unless policy.yaml names a weather entity: no route then, so the tool is not listed."""
    location: LocationUseCase | None = None
    """None unless policy.yaml has a `location` key: no route then, so the tool is not listed."""
    scenes: SceneUseCase | None = None
    """None unless policy.yaml says `agent_scenes`: no routes then, so neither tool is listed."""


class BusOutboxCue:
    """`OutboxCue` and `ToolsCue` over the SDK's subscription bus, both payload-free.

    "Read your outbox again" goes to whoever listens for that outbox, "list the tools again" to
    every stream that asked for tool-list changes.

    The composition root owns the one cue: it calls `end_streams` after every reload of the
    clients document, for the clients it changed, and `close` before the HTTP server stops, or open
    streams hold the shutdown.
    """

    def __init__(self) -> None:
        self._bus = InMemorySubscriptionBus()
        self._streams: dict[ClientId, ListenHandler] = {}
        self._open: Counter[ClientId] = Counter()
        self._closed = False

    async def cue(self, outbox_uri: str) -> None:
        """Tell whoever listens for `outbox_uri` to fetch it again. Never raises, never waits."""
        await self._bus.publish(ResourceUpdated(uri=outbox_uri))

    async def tools_changed(self) -> None:
        """Tell every node that listens to list its tools again. Never raises, never waits."""
        await self._bus.publish(ToolsListChanged())

    async def serve(
        self, node: ClientId, ctx: _Ctx, params: types.SubscriptionsListenRequestParams
    ) -> types.SubscriptionsListenResult:
        """Serve one cue stream of `node` until it ends. The caller has checked who `node` is.

        Raises `MCPError` once the cue is closed, or at `MAX_STREAMS_PER_NODE` open streams.
        """
        if self._closed:
            raise MCPError(types.METHOD_NOT_FOUND, "Method not found")
        if self._open[node] >= MAX_STREAMS_PER_NODE:
            raise MCPError(types.INTERNAL_ERROR, "Subscription limit reached")
        self._open[node] += 1
        try:
            streams = self._streams.setdefault(node, ListenHandler(self._bus))
            return await streams(ctx, params)
        finally:
            self._open[node] -= 1

    def end_streams(self, nodes: Iterable[ClientId]) -> None:
        """End the open streams of `nodes` gracefully, so that each listens and is checked again.

        Only of those whose entry changed: a node takes the end of its stream for the end of its
        connection, and drops the call it has in flight.
        """
        for node in nodes:
            if (streams := self._streams.pop(node, None)) is not None:
                streams.close()

    def close(self) -> None:
        """End every open stream and serve no new one: the server is shutting down."""
        self._closed = True
        self.end_streams(tuple(self._streams))


def build_voice_server(
    services: VoiceServices,
    clock: Clock,
    ids: IdSource,
    telemetry: Telemetry,
    *,
    cue: BusOutboxCue,
    state_keys: Sequence[str] | None = None,
    routines: Sequence[Routine] = (),
) -> Server[Any]:
    """Build the server object of the voice mount. Build a fresh one per ASGI app.

    `cue` must be the cue the announcement pull was given; `state_keys` is the key ring of
    `state_security`, and a ring the SDK refuses raises `ValueError`. `routines` are those of
    policy.yaml, in its order. A caller with none of them is not listed `run_routine`: a tool that
    can do nothing is not, and a model that is not shown it does not call it with a routine it
    made up. With some, its description names each one there is for the caller, so that no client
    has to. `run_scene` names the agent scenes each caller may see. All of it is worked out at
    every `tools/list`, from the caller's entry as clients.yaml has it then.
    """
    routes, scenes = _routes(services), services.scenes

    def runs(client: Client) -> list[Routine]:
        return [routine for routine in routines if client.may_run(routine.routine_id)]

    def describe(client: Client) -> Mapping[EntryPoint, str]:
        names = () if scenes is None else scenes.names_for(client)
        return tool_descriptions(runs(client), names, client.confirm)

    door = MountDoor(
        MOUNT,
        services.clients,
        services.guard,
        clock,
        ids,
        telemetry,
        served=frozenset(routes),
        describe=describe,
        offers=lambda client, tool: tool is not EntryPoint.RUN_ROUTINE or bool(runs(client)),
    )
    mount = _VoiceMount(services, routes, door, cue)
    server = door.server(
        SERVER_NAME,
        mount.call_tool,
        on_list_resources=mount.list_resources,
        on_read_resource=mount.read_resource,
        on_subscriptions_listen=mount.listen,
    )
    # Outermost first: the door's, the SDK's own span, the state boundary. Without the boundary
    # a handler would see, and trust, whatever `requestState` a client cared to send.
    server.middleware.append(state_boundary(telemetry, audience=server.name, keys=state_keys))
    return server


def _route[RequestT](
    parse: Callable[[Mapping[str, object]], RequestT],
    call: Callable[[CallContext, RequestT, ConfirmationRound], Awaitable[ToolOutcome]],
) -> _Route:
    """Pair a tool's parser with its use case.

    Parsing runs first and alone, so only an `InvalidValueError` from the arguments counts as the
    client's mistake; one raised by a use case is a bug.
    """

    def prepare(raw: Mapping[str, object]) -> _Prepared:
        request = parse(raw)
        return lambda ctx, confirmation: call(ctx, request, confirmation)

    return prepare


def _routes(services: VoiceServices) -> Mapping[EntryPoint, _Route]:
    control, reads, node = services.control, services.reads, services.node
    parse, weather, location = arguments, services.weather, services.location
    served: dict[EntryPoint, _Route] = {}
    if weather is not None:  # a tool that can do nothing is not listed: no route, not served
        ask = weather.weather
        served[EntryPoint.WEATHER] = _route(parse.parse_weather, lambda ctx, r, _: ask(ctx, r))
    if location is not None:
        where = location.location
        served[EntryPoint.LOCATION] = _route(parse.parse_location, lambda ctx, _r, _c: where(ctx))
    scenes = services.scenes
    if scenes is not None:
        served[EntryPoint.RUN_SCENE] = _route(parse.parse_run_scene, scenes.run_scene)
        served[EntryPoint.SAVE_SCENE] = _route(parse.parse_save_scene, scenes.save_scene)
    return served | {
        EntryPoint.HANDLE_UTTERANCE: _route(
            parse.parse_handle_utterance, services.fast_path.handle_utterance
        ),
        EntryPoint.ACT: _route(parse.parse_act, control.act),
        EntryPoint.RUN_ROUTINE: _route(parse.parse_run_routine, control.run_routine),
        EntryPoint.UNDO: _route(parse.parse_undo, control.undo),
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
        not_offered = self.door.not_offered(ctx, params.name)
        if not_offered is not None and not_offered.client.routines is not None:
            await self._leave_a_trail(not_offered, params.arguments or {}, started)
        call = self.door.open_call(ctx, params.name)
        # A state this server did not write rises from here to the state boundary, which reports
        # it and answers like a forged one. No use case runs.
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

    async def _leave_a_trail(
        self, call: CallContext, raw: Mapping[str, object], started: float
    ) -> None:
        """Take a call to `run_routine` that the caller's OWN list leaves nothing the usual way.

        It is refused there, charged and written down as every routine outside a list is, so that
        the owner reads of it. The caller is not told: its answer is "Unknown tool" all the same.
        """

        async def work() -> tuple[ToolEnvelope, None]:
            outcome = await self._outcome(call, raw, ConfirmationRound(), started)
            return outcome if isinstance(outcome, ToolEnvelope) else outcome.envelope, None

        with contextlib.suppress(CrashedError):  # reported already
            await self.door.run_observed(call, work)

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
        """Serve one resource. Every refusal is the same "Unknown resource", on purpose."""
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
            # Invalid arguments are ours to answer. The call still costs a token and is still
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

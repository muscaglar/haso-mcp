"""The MCP server for `/household/mcp`: calendar, notes, to-do, phones and speech, for a model.

A THIRD separate server object with its own tool registry. It serves only the tools whose source
household.yaml configures, and its object graph holds nothing that can act on the house but the
ONE script household.yaml names for `say_in_room`, which it can only start. A write may come back
as a question, for a client whose own `confirm` is `always`: the voice mount's round, sealed for
this mount alone.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mcp import types
from mcp.server import Server, ServerRequestContext

from haso_house.domain import (
    CallContext,
    Client,
    ConfirmationRound,
    EntryPoint,
    InvalidValueError,
    Mount,
    ReasonCode,
    ToolOutcome,
)
from haso_house.domain import ToolEnvelope as Envelope
from haso_house.ports import (
    AgendaUseCase,
    CallGuard,
    ClientDirectory,
    Clock,
    IdSource,
    LogEvent,
    NotesUseCase,
    PhoneUseCase,
    SpeechUseCase,
    Telemetry,
    TodoUseCase,
)
from haso_mcp import arguments
from haso_mcp.auth import CrashedError, MountDoor, crash_result
from haso_mcp.confirmation import read_round, state_boundary, to_input_required
from haso_mcp.descriptions import household_descriptions
from haso_mcp.envelope import to_call_result

MOUNT = Mount.HOUSEHOLD
SERVER_NAME = "haso-household"

_Ctx = ServerRequestContext[Any, Any]
_ToolAnswer = types.CallToolResult | types.InputRequiredResult
_Route = Callable[[CallContext, Mapping[str, object], ConfirmationRound], Awaitable[ToolOutcome]]


@dataclass(frozen=True, slots=True)
class HouseholdServices:
    """The driving ports behind the household mount; a source the owner left out is None."""

    agenda: AgendaUseCase | None
    notes: NotesUseCase | None
    guard: CallGuard
    clients: ClientDirectory
    todo: TodoUseCase | None = None
    phones: PhoneUseCase | None = None
    speech: SpeechUseCase | None = None


def build_household_server(
    services: HouseholdServices,
    clock: Clock,
    ids: IdSource,
    telemetry: Telemetry,
    *,
    reads_taint: bool = True,
    people: Sequence[str] = (),
    lists: Sequence[str] = (),
    state_keys: Sequence[str] | None = None,
) -> Server[Any]:
    """Build the server object of the household mount. Build a fresh one per ASGI app.

    `reads_taint` is household.yaml's: what the tools' descriptions say a read costs, which must
    be what the desk behind them does. `people` are the names of its `phones`, which the
    description of `send_to_phone` lists, and `lists` those of its to-do lists, the default one
    first, for the three to-do tools. `say_in_room`'s description names the speech rooms, and
    each write says to a client with `confirm: always` that the server asks first. `state_keys` is
    the key ring of `state_security`.
    """
    routes = _routes(services)
    rooms = () if services.speech is None else services.speech.rooms

    def describe(client: Client) -> Mapping[EntryPoint, str]:
        return household_descriptions(reads_taint, people, rooms, lists, confirm=client.confirm)

    door = MountDoor(
        MOUNT,
        services.clients,
        services.guard,
        clock,
        ids,
        telemetry,
        served=frozenset(routes),
        describe=describe,
    )
    mount = _HouseholdMount(routes, door)
    server = door.server(SERVER_NAME, mount.call_tool)
    server.middleware.append(state_boundary(telemetry, audience=server.name, keys=state_keys))
    return server


def _routes(services: HouseholdServices) -> Mapping[EntryPoint, _Route]:
    """One route per SERVED tool. Parsing runs first, so a bad argument never reaches a source."""
    agenda, notes, todo, parse = services.agenda, services.notes, services.todo, arguments
    phones = services.phones
    routes: dict[EntryPoint, _Route] = {}
    if agenda is not None:
        routes[EntryPoint.AGENDA] = lambda ctx, raw, _: agenda.agenda(ctx, parse.parse_agenda(raw))
    if notes is not None:
        routes |= {
            EntryPoint.NOTES_SEARCH: lambda ctx, raw, _: notes.notes_search(
                ctx, parse.parse_notes_search(raw)
            ),
            EntryPoint.NOTES_READ: lambda ctx, raw, _: notes.notes_read(
                ctx, parse.parse_notes_read(raw)
            ),
            EntryPoint.NOTES_APPEND: lambda ctx, raw, answer: notes.notes_append(
                ctx, parse.parse_notes_append(raw), answer
            ),
        }
    if todo is not None:
        routes |= {
            EntryPoint.TODO_LIST: lambda ctx, raw, _: todo.todo_list(
                ctx, parse.parse_todo_list(raw)
            ),
            EntryPoint.TODO_ADD: lambda ctx, raw, answer: todo.todo_add(
                ctx, parse.parse_todo_item(raw), answer
            ),
            EntryPoint.TODO_DONE: lambda ctx, raw, answer: todo.todo_done(
                ctx, parse.parse_todo_item(raw), answer
            ),
        }
    if phones is not None:
        routes[EntryPoint.SEND_TO_PHONE] = lambda ctx, raw, answer: phones.send_to_phone(
            ctx, parse.parse_send_to_phone(raw), answer
        )
    speech = services.speech
    if speech is not None:
        routes[EntryPoint.SAY_IN_ROOM] = lambda ctx, raw, answer: speech.say_in_room(
            ctx, parse.parse_say_in_room(raw), answer
        )
    return routes


@dataclass(frozen=True, slots=True)
class _HouseholdMount:
    """The request handler of the household mount. One per server; holds no per-call state."""

    routes: Mapping[EntryPoint, _Route]
    door: MountDoor

    async def call_tool(self, ctx: _Ctx, params: types.CallToolRequestParams) -> _ToolAnswer:
        """Answer one tool call: an envelope, a question before a write, or "unknown tool"."""
        door = self.door
        started = door.clock.monotonic()
        call = door.open_call(ctx, params.name)
        confirmation = read_round(  # a state this server did not write rises to the boundary
            ctx.protocol_version, params.request_state, params.input_responses
        )

        async def work() -> tuple[Envelope, _ToolAnswer]:
            try:  # building the answer only PARSES: a use case runs when it is awaited
                answering = self.routes[call.tool](call, params.arguments or {}, confirmation)
            except InvalidValueError:
                # Charged and audited like any call; the parser's text is dropped.
                outcome = await door.charge_and_conclude(
                    call, ReasonCode.INVALID_ARGUMENTS, started
                )
            else:
                outcome = await answering
            if isinstance(outcome, Envelope):
                return outcome, to_call_result(outcome)
            asked = outcome.challenge.binding.kind
            door.telemetry.event(LogEvent.CONFIRMATION_REQUESTED, kind=asked)
            return outcome.envelope, to_input_required(outcome)

        try:
            return await door.run_observed(call, work)
        except CrashedError:
            return crash_result()

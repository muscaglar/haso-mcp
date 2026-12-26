"""Driving ports: the application services an adapter calls, one method per tool.

`haso_house.usecases` implements them. Arguments arrive as validated domain values, and every
expected condition (a refusal, a house that is down) is a `ToolEnvelope`, never an exception.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain import (
    ActRequest,
    AgendaRange,
    CallContext,
    Client,
    ConfirmationRound,
    ContextDocument,
    EntityId,
    ExplainRequest,
    FindRequest,
    HasoError,
    HistoryRequest,
    ListingRequest,
    NodeManifest,
    NotesSearchRequest,
    OutboxAck,
    OutboxItem,
    PhoneMessageRequest,
    ReadQuery,
    ReasonCode,
    RoutineRequest,
    RunSceneRequest,
    SaveSceneRequest,
    SayInRoomRequest,
    TailRequest,
    TodoItemRequest,
    ToolEnvelope,
    ToolOutcome,
    UndoRequest,
    UtteranceRequest,
    WeatherRequest,
)


class ResourceRefusedError(HasoError):
    """A resource read was refused. Resources have no envelope, so this is how a use case says no.

    `reason` is for the audit trail and the telemetry; the adapter answers every refusal alike.
    """

    def __init__(self, reason: ReasonCode) -> None:
        super().__init__(f"resource read refused: {reason.value}")
        self.reason = reason


class ControlUseCase(Protocol):
    """Actuation a language model asks for (`haso_house.usecases.control`). Scope `house:act`."""

    async def act(
        self, ctx: CallContext, request: ActRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Resolve, decide and, if allowed, carry out one action.

        Returns a `PendingConfirmation` when policy asks for one; the retry arrives with
        `confirmation.is_retry` set.
        """
        ...

    async def run_routine(
        self, ctx: CallContext, request: RoutineRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Run one routine declared in policy.yaml. WITNESS tier unless it is marked key-alone."""
        ...

    async def undo(
        self, ctx: CallContext, request: UndoRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Reverse the caller's last executed action, through the same path as any other action.

        Only within five minutes, only while nothing else ran for that client, and one level
        only; `nothing_to_undo` or `not_undoable` otherwise.
        """
        ...


class FastPathUseCase(Protocol):
    """The harness-only fast path (`haso_house.usecases.control`). Scope `house:act`."""

    async def handle_utterance(
        self, ctx: CallContext, request: UtteranceRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Handle a sentence without a language model, or answer `miss` so the client falls back.

        A sentence that names a routine of policy.yaml, whole, is that routine's `run_routine`.
        """
        ...


class SceneUseCase(Protocol):
    """Agent scenes (`haso_house.usecases.agent_scenes`). Scope `house:act`.

    Wired, and its two tools listed, only when policy.yaml says `agent_scenes`.
    """

    async def save_scene(
        self, ctx: CallContext, request: SaveSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Keep how the lights of one area look now, under a name, once the person said yes.

        Every save asks first, wake word or not; a tainted session is refused.
        """
        ...

    async def run_scene(
        self, ctx: CallContext, request: RunSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Set each light of one scene as it was kept: `act` on each light, under policy."""
        ...

    def names_for(self, client: Client) -> tuple[str, ...]:
        """The names of the scenes `client` may see, for the description of `run_scene`."""
        ...


class ReadUseCase(Protocol):
    """Reads for a voice client (`haso_house.usecases.reads`). Scope `house:read`."""

    async def find(self, ctx: CallContext, request: FindRequest) -> ToolEnvelope:
        """Search for entities the caller may read."""
        ...

    async def query(self, ctx: CallContext, query: ReadQuery) -> ToolEnvelope:
        """Answer one question about state or history, for entities the caller may read."""
        ...

    async def context_document(self, ctx: CallContext, document: ContextDocument) -> str:
        """Return the text of a context resource. `ctx.tool` is `RESOURCE_CONTEXT`.

        The house map and the vocabulary (the names the caller is likely to say, for a node's
        speech to text) hold only what the caller may read.

        Raises:
            ResourceRefusedError: Admission refused the read (scope, suspension, rate limit), or
                the house map or the vocabulary cannot be served (the mirror is not synced).
        """
        ...


class WeatherUseCase(Protocol):
    """The weather read of a voice client (`haso_house.usecases.weather`). Scope `house:read`.

    Wired, and its tool listed, only when policy.yaml names a weather entity.
    """

    async def weather(self, ctx: CallContext, request: WeatherRequest) -> ToolEnvelope:
        """Answer the current weather and, for a period, its forecast: typed fields only."""
        ...


class LocationUseCase(Protocol):
    """Where the house is, for a voice client (`haso_house.usecases.location`). Scope `house:read`.

    Wired, and its tool listed, only when policy.yaml has a `location` key.
    """

    async def location(self, ctx: CallContext) -> ToolEnvelope:
        """Answer the owner's words for the place, the rounded coordinates, country and zone."""
        ...


class NodeUseCase(Protocol):
    """A node's housekeeping (`haso_house.usecases.announcements`). Scope `node:self`."""

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range and answer with the outbox URI and the policy serial.

        Called outside a turn, every 30 seconds: never consult the taint ledger here.
        """
        ...

    async def read_outbox(self, ctx: CallContext, uri: str) -> tuple[OutboxItem, ...]:
        """Return the caller's pending announcements, and taint its sessions if any is tainted.

        `ctx.tool` is `RESOURCE_OUTBOX`.

        Raises:
            ResourceRefusedError: Admission refused the read, or the URI is unknown or is not the
                caller's own (`out_of_scope`).
        """
        ...

    async def acknowledge(self, ctx: CallContext, ack: OutboxAck) -> ToolEnvelope:
        """Record what the node did with an announcement and remove it from the queue."""
        ...


class OperatorUseCase(Protocol):
    """Read-only diagnostics (`haso_house.usecases.operator`). Scope `operator:read`.

    Every result passes the attribute allow-list and has token-bearing fields redacted.
    """

    async def registry_list(self, ctx: CallContext, request: ListingRequest) -> ToolEnvelope:
        """List entities, areas or clients from the server's own mirror."""
        ...

    async def entity_get(self, ctx: CallContext, entity_id: EntityId) -> ToolEnvelope:
        """Describe one entity: registry entry, state and allow-listed attributes."""
        ...

    async def history(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return state changes of up to eight entities."""
        ...

    async def logbook(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return logbook lines of up to eight entities."""
        ...

    async def system_log(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        """Return the newest entries of Home Assistant's system log."""
        ...

    async def audit_tail(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        """Return the newest records of this server's audit trail."""
        ...


class ExplainUseCase(Protocol):
    """`policy_explain` (`haso_house.usecases.operator`). Scope `operator:read`.

    Built from a `PolicyExplainer` and nothing that can act: no executor, no challenge ledger.
    """

    async def explain(self, ctx: CallContext, request: ExplainRequest) -> ToolEnvelope:
        """Say what WOULD happen if the named client asked for this. Nothing is executed."""
        ...


class AgendaUseCase(Protocol):
    """`agenda` of the household mount (`haso_house.household`). Scope `household:read`."""

    async def agenda(self, ctx: CallContext, span: AgendaRange) -> ToolEnvelope:
        """Return the events of the owner's listed calendars.

        A successful read taints the session, unless household.yaml says `reads_taint: false`.
        """
        ...


class NotesUseCase(Protocol):
    """The notes tools of the household mount. Every note is untrusted text on every read."""

    async def notes_search(self, ctx: CallContext, request: NotesSearchRequest) -> ToolEnvelope:
        """Return the notes that hold the query as a plain substring.

        A successful search taints the session, unless household.yaml says `reads_taint: false`.
        """
        ...

    async def notes_read(self, ctx: CallContext, note_id: str) -> ToolEnvelope:
        """Return one note by the id a search issued; any other id is `no_match`."""
        ...

    async def notes_append(
        self, ctx: CallContext, text: str, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Append one line to the voice inbox. Scope `household:write`; refused when tainted."""
        ...


class TodoUseCase(Protocol):
    """The to-do tools of the household mount, over the lists household.yaml names.

    A caller picks a list by the owner's NAME for it (None: the default list), never by entity.
    Item summaries are untrusted text; the two writes are refused once the session is tainted.
    """

    async def todo_list(self, ctx: CallContext, list_name: str | None) -> ToolEnvelope:
        """Return the open items of one list, summaries only.

        A successful read taints the session, unless household.yaml says `reads_taint: false`.
        """
        ...

    async def todo_add(
        self, ctx: CallContext, request: TodoItemRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Add every item of the call to one list, or say which are not. Scope `household:write`."""
        ...

    async def todo_done(
        self, ctx: CallContext, request: TodoItemRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Complete, for each item of the call, the ONE open item whose summary equals it.

        Case does not count. One with no match, or with several, changes nothing, and the answer
        says which. Scope `household:write`.
        """
        ...


class PhoneUseCase(Protocol):
    """The phone tool of the household mount, to the people household.yaml's `phones` lists.

    A caller names a PERSON, never a phone or an action, and never hands over a link: the server
    writes the one a note may carry. A write: refused once the session is tainted.
    """

    async def send_to_phone(
        self, ctx: CallContext, request: PhoneMessageRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Put one note on one listed person's phone. Scope `household:write`.

        Nothing of the note, the person or the phone is audited or logged.
        """
        ...


class SpeechUseCase(Protocol):
    """`say_in_room` of the household mount: one line said in a room household.yaml names.

    The owner's ONE script says it; a caller picks a room by the owner's name for it, never a
    speaker, an entity or a script. Refused once the session is tainted.
    """

    @property
    def rooms(self) -> tuple[str, ...]:
        """The rooms household.yaml names, as it spells them: what the tool's description lists."""
        ...

    async def say_in_room(
        self, ctx: CallContext, request: SayInRoomRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Start the speech script for one room, without waiting for it. Scope `household:write`."""
        ...

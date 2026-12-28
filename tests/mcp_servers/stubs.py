"""Stub use cases for the driving ports, sharing one script.

A stub is three lines: it records what it was given and answers what the test scripted. What a
real use case would answer is the subject of other packages; what the ADAPTER hands over, and what
it makes of the answer, is the subject of this one. No core module of `haso_house` is imported.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from haso_house.domain import (
    ActRequest,
    AgendaRange,
    ArgsDigest,
    CallContext,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    Client,
    ClientId,
    ConfirmationKind,
    ConfirmationRound,
    ContextDocument,
    EntityId,
    EntryPoint,
    ExplainRequest,
    FindRequest,
    HistoryRequest,
    ListingRequest,
    NodeManifest,
    NotesSearchRequest,
    OutboxAck,
    OutboxItem,
    PendingConfirmation,
    PhoneMessageRequest,
    PolicyHash,
    ReadQuery,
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
from haso_house.testing import ELM_EPOCH, Elm

type Reply = ToolOutcome | str | tuple[OutboxItem, ...] | BaseException
"""What a stub answers: an outcome, a document's text, an outbox page, or what it raises."""


@dataclass(frozen=True, slots=True)
class Asked:
    """One call of a driving port, exactly as the adapter made it."""

    method: str
    ctx: CallContext
    request: object
    confirmation: ConfirmationRound | None = None


@dataclass(slots=True)
class Script:
    """What every stub answers, by method name, and everything the stubs were asked.

    Attributes:
        replies: The scripted answer per method; an exception is raised instead of returned.
            An unscripted method answers a plain `ok`.
        asked: Every call, in order.
        scene_names: The agent scenes each client may see, for the description of `run_scene`.
    """

    replies: dict[str, Reply] = field(default_factory=dict[str, Reply])
    asked: list[Asked] = field(default_factory=list[Asked])
    scene_names: dict[ClientId, tuple[str, ...]] = field(
        default_factory=dict[ClientId, tuple[str, ...]]
    )

    def reply(self, asked: Asked) -> Reply:
        self.asked.append(asked)
        answer = self.replies.get(asked.method, ToolEnvelope.ok())
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def outcome(self, asked: Asked) -> ToolOutcome:
        answer = self.reply(asked)
        assert isinstance(answer, ToolEnvelope | PendingConfirmation)
        return answer

    def envelope(self, asked: Asked) -> ToolEnvelope:
        answer = self.reply(asked)
        assert isinstance(answer, ToolEnvelope)
        return answer

    @property
    def only(self) -> Asked:
        """The one call that reached a use case."""
        (asked,) = self.asked
        return asked


@dataclass(frozen=True, slots=True)
class StubControl:
    script: Script

    async def act(
        self, ctx: CallContext, request: ActRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("act", ctx, request, confirmation))

    async def run_routine(
        self, ctx: CallContext, request: RoutineRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("run_routine", ctx, request, confirmation))

    async def undo(
        self, ctx: CallContext, request: UndoRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("undo", ctx, request, confirmation))


@dataclass(frozen=True, slots=True)
class StubFastPath:
    script: Script

    async def handle_utterance(
        self, ctx: CallContext, request: UtteranceRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("handle_utterance", ctx, request, confirmation))


@dataclass(frozen=True, slots=True)
class StubReads:
    script: Script

    async def find(self, ctx: CallContext, request: FindRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("find", ctx, request))

    async def query(self, ctx: CallContext, query: ReadQuery) -> ToolEnvelope:
        return self.script.envelope(Asked("query", ctx, query))

    async def context_document(self, ctx: CallContext, document: ContextDocument) -> str:
        answer = self.script.reply(Asked("context_document", ctx, document))
        return answer if isinstance(answer, str) else f"the text of {document.value}"


@dataclass(frozen=True, slots=True)
class StubWeather:
    script: Script

    async def weather(self, ctx: CallContext, request: WeatherRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("weather", ctx, request))


@dataclass(frozen=True, slots=True)
class StubLocation:
    script: Script

    async def location(self, ctx: CallContext) -> ToolEnvelope:
        return self.script.envelope(Asked("location", ctx, None))


@dataclass(frozen=True, slots=True)
class StubScenes:
    script: Script

    async def run_scene(
        self, ctx: CallContext, request: RunSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("run_scene", ctx, request, confirmation))

    async def save_scene(
        self, ctx: CallContext, request: SaveSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("save_scene", ctx, request, confirmation))

    def names_for(self, client: Client) -> tuple[str, ...]:
        return self.script.scene_names.get(client.client_id, ())


@dataclass(frozen=True, slots=True)
class StubNode:
    script: Script

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        return self.script.envelope(Asked("node_hello", ctx, manifest))

    async def read_outbox(self, ctx: CallContext, uri: str) -> tuple[OutboxItem, ...]:
        answer = self.script.reply(Asked("read_outbox", ctx, uri))
        return answer if isinstance(answer, tuple) else ()

    async def acknowledge(self, ctx: CallContext, ack: OutboxAck) -> ToolEnvelope:
        return self.script.envelope(Asked("outbox_ack", ctx, ack))


@dataclass(frozen=True, slots=True)
class StubOperator:
    script: Script

    async def registry_list(self, ctx: CallContext, request: ListingRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("registry_list", ctx, request))

    async def entity_get(self, ctx: CallContext, entity_id: EntityId) -> ToolEnvelope:
        return self.script.envelope(Asked("entity_get", ctx, entity_id))

    async def history(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("history", ctx, request))

    async def logbook(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("logbook", ctx, request))

    async def system_log(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("system_log", ctx, request))

    async def audit_tail(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("audit_tail", ctx, request))


@dataclass(frozen=True, slots=True)
class StubExplain:
    script: Script

    async def explain(self, ctx: CallContext, request: ExplainRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("policy_explain", ctx, request))


@dataclass(frozen=True, slots=True)
class StubAgenda:
    script: Script

    async def agenda(self, ctx: CallContext, span: AgendaRange) -> ToolEnvelope:
        return self.script.envelope(Asked("agenda", ctx, span))


@dataclass(frozen=True, slots=True)
class StubNotes:
    script: Script

    async def notes_search(self, ctx: CallContext, request: NotesSearchRequest) -> ToolEnvelope:
        return self.script.envelope(Asked("notes_search", ctx, request))

    async def notes_read(self, ctx: CallContext, note_id: str) -> ToolEnvelope:
        return self.script.envelope(Asked("notes_read", ctx, note_id))

    async def notes_append(
        self, ctx: CallContext, text: str, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("notes_append", ctx, text, confirmation))


@dataclass(frozen=True, slots=True)
class StubTodo:
    script: Script

    async def todo_list(self, ctx: CallContext, list_name: str | None) -> ToolEnvelope:
        return self.script.envelope(Asked("todo_list", ctx, list_name))

    async def todo_add(
        self, ctx: CallContext, request: TodoItemRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("todo_add", ctx, request, confirmation))

    async def todo_done(
        self, ctx: CallContext, request: TodoItemRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("todo_done", ctx, request, confirmation))


@dataclass(frozen=True, slots=True)
class StubPhones:
    script: Script

    async def send_to_phone(
        self, ctx: CallContext, request: PhoneMessageRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("send_to_phone", ctx, request, confirmation))


@dataclass(frozen=True, slots=True)
class StubSpeech:
    script: Script
    rooms: tuple[str, ...] = ()

    async def say_in_room(
        self, ctx: CallContext, request: SayInRoomRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        return self.script.outcome(Asked("say_in_room", ctx, request, confirmation))


PROMPT = "Shall I open the lounge blind?"
"""The server-authored prompt of the scripted challenge."""


def pending(kind: ConfirmationKind, challenge_id: str = "challenge-1") -> PendingConfirmation:
    """The "not yet" a use case answers when policy asks for a confirmation of this kind."""
    binding = ChallengeBinding(
        ClientId("kitchen-node"),
        EntryPoint.ACT,
        ArgsDigest("digest-1"),
        kind,
        (Elm.lounge_blind,),
        PolicyHash("hash-1"),
    )
    deadline = ELM_EPOCH + timedelta(seconds=45)
    challenge = Challenge(ChallengeId(challenge_id), binding, ELM_EPOCH, deadline, PROMPT)
    return PendingConfirmation.of(challenge, ELM_EPOCH)

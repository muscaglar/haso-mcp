"""Stub use cases for the driving ports, sharing one script.

A stub is three lines: it records what it was given and answers what the test scripted. What a
real use case would answer is the subject of other packages; what the ADAPTER hands over, and what
it makes of the answer, is the subject of this one. No core module of `haso_house` is imported.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from haso_house.domain.actions import ActRequest, RoutineRequest, UtteranceRequest
from haso_house.domain.challenges import Challenge, ChallengeBinding, ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound, PendingConfirmation, ToolOutcome
from haso_house.domain.context import CallContext
from haso_house.domain.diagnostics import (
    ExplainRequest,
    HistoryRequest,
    ListingRequest,
    TailRequest,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, EntityId, PolicyHash
from haso_house.domain.node import NodeManifest
from haso_house.domain.outbox import OutboxAck, OutboxItem
from haso_house.domain.readings import ReadQuery
from haso_house.domain.resolution import FindRequest
from haso_house.domain.resources import ContextDocument
from haso_house.ports.application import (
    ControlUseCase,
    ExplainUseCase,
    FastPathUseCase,
    NodeUseCase,
    OperatorUseCase,
    ReadUseCase,
)
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import ELM_EPOCH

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
    """

    replies: dict[str, Reply] = field(default_factory=dict[str, Reply])
    asked: list[Asked] = field(default_factory=list[Asked])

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


def fits_the_ports(script: Script) -> None:
    """Pyright checks here that every stub is what its driving port asks for."""
    control: ControlUseCase = StubControl(script)
    fast_path: FastPathUseCase = StubFastPath(script)
    reads: ReadUseCase = StubReads(script)
    node: NodeUseCase = StubNode(script)
    operator: OperatorUseCase = StubOperator(script)
    explain: ExplainUseCase = StubExplain(script)
    assert all((control, fast_path, reads, node, operator, explain))

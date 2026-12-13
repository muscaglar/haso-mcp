"""What every test of the actuation use cases stands on: Elm Cottage, and a double of every port.

`Rig` wires the three services to the journaling doubles, and the routines of Elm Cottage's
policy.yaml to two of them. The small builders below state what policy answers (the scripted
policy knows no rules of its own) and what a client sends.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from haso_house.domain import (
    NOTHING_LEFT_OUT,
    ActionKind,
    ActRequest,
    ApprovalMinter,
    Approved,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallContext,
    Challenge,
    Client,
    ConfirmationKind,
    ConfirmationProof,
    ConfirmationRound,
    DecisionId,
    EntityId,
    EntityLimits,
    EntityState,
    EntryPoint,
    EventOrigin,
    Evidence,
    EvidenceKind,
    FastPathPlan,
    HouseService,
    HouseSnapshot,
    IdempotencyKey,
    JsonObject,
    LeftOut,
    NeedsConfirmation,
    PendingConfirmation,
    PolicyHash,
    ReasonCode,
    Refused,
    RoutineId,
    RoutineRequest,
    ServiceCall,
    SessionId,
    SoftAnswer,
    TargetSelector,
    Tier,
    ToolEnvelope,
    ToolOutcome,
    TurnClaims,
    UtteranceRequest,
    ValueAdjustment,
)
from haso_house.testing import (
    KITCHEN_BUTTON,
    Elm,
    FakeClock,
    RecordingTelemetry,
    SequentialIdSource,
    actuation_ref,
    approval_authority,
    call_context,
    elm_clients,
    elm_policy,
    elm_snapshot,
    kitchen_node,
)
from haso_house.usecases import (
    ActuationDeps,
    AnswerMemory,
    ControlService,
    FastPathService,
    MutedVolumes,
    UndoMemory,
)
from tests.usecases_actuation.doubles import (
    Journal,
    JournalingAudit,
    JournalingClients,
    JournalingGuard,
    JournalingHouse,
    JournalingLedger,
    JournalingLimiter,
    JournalingLookup,
    JournalingPlanner,
    JournalingPolicy,
    JournalingRunner,
    JournalingTaint,
)

HASH = PolicyHash("policy-hash-1")
FIRST = ConfirmationRound()
"""A first call over a transport that can carry a confirmation round."""


@dataclass(slots=True)
class Rig:
    """The services under test, every double around them, and the journal they all write to."""

    journal: Journal = field(default_factory=list[str])
    clock: FakeClock = field(default_factory=FakeClock)
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    minter: ApprovalMinter = field(default_factory=lambda: approval_authority()[1])
    limits: EntityLimits = field(default_factory=EntityLimits)
    answers_kept: int = 256
    """How many answers the answer memory holds; 0 is a memory that has lost every answer."""
    guard: JournalingGuard = field(init=False)
    taint: JournalingTaint = field(init=False)
    clients: JournalingClients = field(init=False)
    house: JournalingHouse = field(init=False)
    lookup: JournalingLookup = field(init=False)
    planner: JournalingPlanner = field(init=False)
    policy: JournalingPolicy = field(init=False)
    runner: JournalingRunner = field(init=False)
    limiter: JournalingLimiter = field(init=False)
    challenges: JournalingLedger = field(init=False)
    audit: JournalingAudit = field(init=False)
    deps: ActuationDeps = field(init=False)
    control: ControlService = field(init=False)
    fast_path: FastPathService = field(init=False)

    def __post_init__(self) -> None:
        journal, clock, telemetry = self.journal, self.clock, self.telemetry
        self.guard = JournalingGuard(journal)
        self.taint = JournalingTaint(journal)
        self.clients = JournalingClients(elm_clients(), clock, journal)
        self.house = JournalingHouse(elm_snapshot(clock), journal)
        self.lookup = JournalingLookup(journal)
        self.planner = JournalingPlanner(journal)
        self.policy = JournalingPolicy(journal, telemetry)
        self.runner = JournalingRunner(clock, journal, telemetry)
        self.limiter = JournalingLimiter(journal)
        ids = SequentialIdSource("challenge")
        self.challenges = JournalingLedger(clock, ids, journal, telemetry)
        self.audit = JournalingAudit(clock, journal, telemetry)
        self.deps = ActuationDeps(
            guard=self.guard,
            taint=self.taint,
            clients=self.clients,
            house=self.house,
            policy=self.policy,
            runner=self.runner,
            challenges=self.challenges,
            limiter=self.limiter,
            audit=self.audit,
            clock=clock,
            ids=SequentialIdSource("decision"),
            telemetry=telemetry,
            undo=UndoMemory(clock, telemetry),
            answers=AnswerMemory(clock, telemetry, capacity=self.answers_kept),
            limits=self.limits,
            muted=MutedVolumes(telemetry),
        )
        routines = elm_policy().routines
        self.control = ControlService(self.deps, self.lookup, routines=routines)
        self.fast_path = FastPathService(self.deps, self.planner, routines=routines)

    def approves(
        self,
        *entity_ids: EntityId,
        service: HouseService = HouseService.LIGHT_TURN_ON,
        tool: EntryPoint = EntryPoint.ACT,
        tier: Tier = Tier.KEY_ALONE,
        proof: ConfirmationProof | None = None,
        policy_hash: PolicyHash = HASH,
        data: JsonObject | None = None,
        adjustment: ValueAdjustment | None = None,
        decision_id: str = "scripted",
        left_out: LeftOut = NOTHING_LEFT_OUT,
        volume_unknown: tuple[EntityId, ...] = (),
    ) -> Approved:
        """Script policy's next answer: go ahead, with one call of `service` on `entity_ids`.

        The real engine mints under the id of the decision it was asked for. A test that tells
        two actions apart (an action, and its undo) gives each approval a `decision_id`.
        `left_out` is what of a look the lights could not take; `volume_unknown` the players
        that cannot mute an `unmute` sends nothing.
        """
        action = self.minter.mint(
            decision_id=DecisionId(decision_id),
            client_id=kitchen_node().client_id,
            tool=tool,
            tier=tier,
            calls=(ServiceCall(service, entity_ids, data or {}),),
            ref=actuation_ref(),
            policy_hash=policy_hash,
            approved_at=self.clock.now(),
            proof=proof,
        )
        decision = Approved(action, adjustment, left_out, volume_unknown)
        self.policy.decisions.append(decision)
        return decision

    def asks(self, kind: ConfirmationKind, *entity_ids: EntityId) -> NeedsConfirmation:
        """Script policy's next answer: allowed once confirmed."""
        tier = Tier.KEY_ALONE if kind is ConfirmationKind.SOFT else Tier.WITNESS
        prompt = "Shall I go ahead?" if kind is ConfirmationKind.SOFT else "Press the button."
        decision = NeedsConfirmation(DecisionId("scripted"), kind, tier, entity_ids, HASH, prompt)
        self.policy.decisions.append(decision)
        return decision

    def refuses(
        self,
        reason: ReasonCode,
        *,
        tier: Tier | None = None,
        blocked: tuple[EntityId, ...] = (),
        counted: int | None = None,
        say: str | None = None,
    ) -> Refused:
        """Script policy's next answer: no."""
        decision = Refused(DecisionId("scripted"), reason, tier, blocked, counted, say)
        self.policy.decisions.append(decision)
        return decision

    def press_the_button(self) -> Evidence:
        """Offer the ledger what the witness watcher would: a LOCAL press of the kitchen button."""
        evidence = Evidence(
            EvidenceKind.ENTITY_EDGE,
            kitchen_node().client_id,
            KITCHEN_BUTTON,
            Elm.kitchen_button,
            self.clock.now(),
            EventOrigin.LOCAL,
        )
        assert self.challenges.offer(evidence)
        return evidence

    def shows(self, *states: EntityState) -> None:
        """Let the mirror show `states` in place of Elm Cottage's own: a new snapshot."""
        seen = elm_snapshot(self.clock, generation=2)
        changed = {state.entity_id: state for state in states}
        self.house.replace(
            HouseSnapshot.build(
                entities=seen.entities.values(),
                areas=seen.areas.values(),
                states=[changed.get(s.entity_id, s) for s in seen.states.values()],
                synced_at=seen.synced_at,
                connection_id=seen.connection_id,
                generation=seen.generation,
            )
        )

    def records(self, kind: AuditKind, event: AuditEvent | None = None) -> list[AuditRecord]:
        """The audit records of one kind (and event), oldest first."""
        return [r for r in self.audit.of_kind(kind) if event is None or r.event is event]


def ctx(
    tool: EntryPoint = EntryPoint.ACT,
    *,
    claims: TurnClaims | None = None,
    client: Client | None = None,
) -> CallContext:
    """The context an adapter hands over: the kitchen node, in a clean turn after a wake word."""
    return call_context(client or kitchen_node(), tool, claims=claims)


def tainted_claims(*, wake_word: bool) -> TurnClaims:
    """The claims of a session that has consumed untrusted content."""
    return TurnClaims(SessionId("session-1"), wake_word, True, ("web",), "turn on the light")


def turn_on(
    *entity_ids: EntityId,
    area: str | None = None,
    domain: str | None = None,
    key: str = "turn-1-call-1",
) -> ActRequest:
    """An `act` request that names entity ids, or describes targets by area and domain.

    A SECOND action of one test takes a `key` of its own, as a node's harness gives every call:
    the same key with other arguments is an `idempotency_conflict`.
    """
    selector = TargetSelector(entity_ids, area, domain)
    return ActRequest(ActionKind.TURN_ON, selector, IdempotencyKey(key))


def routine(name: str = "goodnight") -> RoutineRequest:
    """A `run_routine` request."""
    return RoutineRequest(RoutineId(name), IdempotencyKey("turn-1-call-1"))


def utterance(text: str = "turn on the kitchen light") -> UtteranceRequest:
    """A `handle_utterance` request."""
    return UtteranceRequest(text, IdempotencyKey("turn-1-call-1"))


def plan_of(rig: Rig, *entity_ids: EntityId) -> FastPathPlan:
    """What the planner made of "turn on the kitchen light", or of a sentence about `entity_ids`."""
    snapshot = elm_snapshot(rig.clock)
    wanted = entity_ids or (Elm.kitchen_ceiling,)
    entities = tuple(snapshot.entities[entity_id] for entity_id in wanted)
    return FastPathPlan("HassTurnOn", ActionKind.TURN_ON, entities)


BLIND = turn_on(Elm.lounge_blind)
"""Wider than the kitchen node's key alone: tests let policy ask for a WITNESS."""

LIGHT = turn_on(Elm.kitchen_ceiling)
"""Inside the kitchen node's own room: tests let policy ask for a SOFT confirmation."""


async def open_challenge(rig: Rig, kind: ConfirmationKind) -> Challenge:
    """Run the first round of a call that policy wants confirmed, and forget its journal."""
    soft = kind is ConfirmationKind.SOFT
    request, entity_id = (LIGHT, Elm.kitchen_ceiling) if soft else (BLIND, Elm.lounge_blind)
    rig.asks(kind, entity_id)
    challenge = pending(await rig.control.act(ctx(), request, FIRST)).challenge
    rig.journal.clear()
    return challenge


async def confirm(rig: Rig, challenge: Challenge) -> ToolOutcome:
    """Confirm `challenge` as its kind asks (a yes, or a press), script an approval, and retry."""
    if challenge.binding.kind is ConfirmationKind.SOFT:
        rig.approves(Elm.kitchen_ceiling)
        return await rig.control.act(ctx(), LIGHT, retry_of(challenge, SoftAnswer.ACCEPTED))
    await rig.clock.advance(1)  # evidence only counts when it is observed AFTER the mint
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )
    return await rig.control.act(ctx(), BLIND, retry_of(challenge))


def retry_of(challenge: Challenge, answer: SoftAnswer | None = None) -> ConfirmationRound:
    """The round a client sends when it retries the call `challenge` was issued for."""
    return ConfirmationRound(challenge_id=challenge.challenge_id, answer=answer)


def answered(call: asyncio.Future[ToolOutcome]) -> ToolOutcome:
    """The answer of a call that was started as a task and must be over by now.

    Tests run on virtual time, so awaiting a call that is unexpectedly still waiting would hang
    the suite for ever. This fails instead.
    """
    assert call.done(), "the call is still waiting for something"
    return call.result()


def pending(outcome: ToolEnvelope | PendingConfirmation) -> PendingConfirmation:
    """Assert that the use case answered "not yet", and return that answer."""
    assert isinstance(outcome, PendingConfirmation), outcome
    return outcome


def final(outcome: ToolEnvelope | PendingConfirmation) -> ToolEnvelope:
    """Assert that the use case gave a final answer, and return it."""
    assert isinstance(outcome, ToolEnvelope), outcome
    return outcome

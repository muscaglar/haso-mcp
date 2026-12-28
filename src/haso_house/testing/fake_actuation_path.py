"""Doubles of the actuation path.

A fixed house view and a simple lookup, a scripted policy, a recording runner and a scripted
planner, a small honest challenge ledger and a scripted witness source.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

from haso_house.domain import (
    DEFAULT_CHALLENGE_TTL_S,
    MAX_CHALLENGE_ROUNDS,
    REPLAY_WINDOW_S,
    ActionKind,
    ActuationRef,
    ApprovedAction,
    AreaId,
    ArgsDigest,
    CallStatus,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    Client,
    ClientId,
    ConfirmationKind,
    ConfirmationProof,
    ConfirmedChallenge,
    DebouncedPress,
    Decision,
    Entity,
    EntityId,
    EntityOutcome,
    EntryPoint,
    Evidence,
    EvidenceKind,
    ExecutionReport,
    FastPathMiss,
    FastPathPlan,
    FindRequest,
    FindResult,
    HouseSnapshot,
    IdempotencyKey,
    PolicyExplanation,
    ProposedAction,
    Resolution,
    ResolutionStatus,
    SoftConfirmation,
    StateChanged,
    TargetSelector,
    ToolEnvelope,
)
from haso_house.ports import (
    ChallengeBusyError,
    ChallengeExpiredError,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    Clock,
    HouseNotSyncedError,
    IdSource,
)


class StaticHouseView:
    """A `HouseView` that serves whatever snapshot the test hands it; None means "not synced".

    `taken` counts the snapshots handed out, to assert that a confirmation took a NEW one.
    """

    def __init__(self, snapshot: HouseSnapshot | None) -> None:
        self._snapshot = snapshot
        self.taken = 0

    @property
    def is_synced(self) -> bool:
        """True while a snapshot is set."""
        return self._snapshot is not None

    def snapshot(self) -> HouseSnapshot:
        """Return the current snapshot, or raise `HouseNotSyncedError` when there is none."""
        if self._snapshot is None:
            raise HouseNotSyncedError("the static house view has no snapshot")
        self.taken += 1
        return self._snapshot

    def replace(self, snapshot: HouseSnapshot | None) -> None:
        """Swap the snapshot, as a resync would (None: the link went down)."""
        self._snapshot = snapshot


class SimpleLookup:
    """A `TargetLookup` without any language: explicit ids, exact area ids, exact names.

    It keeps the port's rules but knows no aliases and no fuzzy matching.
    """

    def resolve(
        self,
        selector: TargetSelector,
        client: Client,
        snapshot: HouseSnapshot,
        *,
        kind: ActionKind | None = None,
    ) -> Resolution:
        """Resolve explicit ids, or every entity of an area that fits domain and name.

        `kind` is accepted and ignored: what a description MEANS for an action is language, and
        this double has none. Give a `domain` where a room holds more than the test is about.
        """
        del kind
        if selector.is_empty:
            return Resolution(ResolutionStatus.EMPTY_SELECTOR)
        if selector.entity_ids:
            unknown = tuple(i for i in selector.entity_ids if snapshot.entity(i) is None)
            if unknown:
                return Resolution(ResolutionStatus.UNKNOWN_ENTITY, unknown_ids=unknown)
            return Resolution(
                ResolutionStatus.MATCHED, tuple(snapshot.entities[i] for i in selector.entity_ids)
            )
        area_id = client.area if selector.area is None else AreaId(selector.area)
        if not selector.is_whole_house and area_id not in snapshot.areas:
            return Resolution(ResolutionStatus.UNKNOWN_AREA)
        pool = (
            sorted(snapshot.entities.values(), key=lambda entity: entity.entity_id)
            if selector.is_whole_house
            else snapshot.entities_in(AreaId(str(area_id)))
        )
        found = tuple(e for e in pool if _fits(e, selector.domain, selector.name))
        status = ResolutionStatus.MATCHED if found else ResolutionStatus.NO_MATCH
        return Resolution(status, found, None if selector.is_whole_house else area_id)

    def find(
        self,
        request: FindRequest,
        client: Client,
        searchable: Sequence[Entity],
        snapshot: HouseSnapshot,
    ) -> FindResult:
        """Match `query` as a substring of the name, among `searchable` only; cut to the limit."""
        del client, snapshot
        words = (request.query or "").lower()
        hits = [
            entity
            for entity in searchable
            if words in entity.name.lower()
            and request.domain in (None, entity.domain)
            and request.area in (None, entity.area_id)
        ]
        return FindResult(tuple(hits[: request.limit]), len(hits))


def _fits(entity: Entity, domain: str | None, name: str | None) -> bool:
    return domain in (None, entity.domain) and (name is None or name.lower() == entity.name.lower())


@dataclass(frozen=True, slots=True)
class Evaluation:
    """One `evaluate` call, as the scripted policy received it."""

    proposal: ProposedAction
    ref: ActuationRef
    snapshot: HouseSnapshot
    proof: ConfirmationProof | None


class ScriptedPolicy:
    """A `PolicyDecider` and `PolicyExplainer` that answers from queues.

    Attributes:
        serial: The policy serial it reports.
        decisions: What `evaluate` answers, first in, first out.
        explanations: What `explain` answers, first in, first out.
        unreadable: Entity ids `readable` filters out.
        evaluations: Every `evaluate` call, in order.
        explained: Every proposal `explain` was asked about, in order.
    """

    def __init__(self, *decisions: Decision, serial: int = 7) -> None:
        self.serial = serial
        self.decisions: list[Decision] = list(decisions)
        self.explanations: list[PolicyExplanation] = []
        self.unreadable: set[EntityId] = set()
        self.evaluations: list[Evaluation] = []
        self.explained: list[ProposedAction] = []

    def evaluate(
        self,
        proposal: ProposedAction,
        ref: ActuationRef,
        snapshot: HouseSnapshot,
        proof: ConfirmationProof | None = None,
    ) -> Decision:
        """Remember the question and answer with the next scripted decision."""
        self.evaluations.append(Evaluation(proposal, ref, snapshot, proof))
        return self.decisions.pop(0)

    def readable(
        self, client: Client, entities: Sequence[Entity], snapshot: HouseSnapshot
    ) -> tuple[Entity, ...]:
        """Let everything through except the ids in `unreadable`."""
        del client, snapshot
        return tuple(entity for entity in entities if entity.entity_id not in self.unreadable)

    def explain(self, proposal: ProposedAction, snapshot: HouseSnapshot) -> PolicyExplanation:
        """Remember the question and answer with the next scripted explanation."""
        del snapshot
        self.explained.append(proposal)
        return self.explanations.pop(0)


class RecordingRunner:
    """An `ActionRunner` that calls nothing and reports every entity as executed.

    Attributes:
        executed: Every action it was given, in order.
        failing: Entity ids to report as FAILED instead.
        late: Entity ids to report as TIMED_OUT instead: they may have changed all the same.
        error: When set, `execute` raises it (an `IdempotencyConflictError`, say).
        gate: When set, a run waits for it before it reports: a run its caller can abandon.
        abandoned: What to tell of each run whose caller hung up, with its action, in order.
    """

    def __init__(self, clock: Clock, failing: Iterable[EntityId] = ()) -> None:
        self._clock = clock
        self.executed: list[ApprovedAction] = []
        self.failing: set[EntityId] = set(failing)
        self.late: set[EntityId] = set()
        self.error: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.abandoned: list[tuple[ApprovedAction, Callable[[ExecutionReport | None], None]]] = []

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        """Remember the action and build the report a real run would have produced."""
        if self.error is not None:
            raise self.error
        self.executed.append(action)
        if self.gate is not None:
            await self.gate.wait()
        return self.report_of(action)

    def when_ended(
        self, action: ApprovedAction, tell: Callable[[ExecutionReport | None], None]
    ) -> None:
        """Keep `tell`: a test ends the abandoned run itself, with `tell(report_of(action))`."""
        self.abandoned.append((action, tell))

    def report_of(self, action: ApprovedAction) -> ExecutionReport:
        """The report a run of `action` that ends now would leave."""
        now = self._clock.now()

        def status(entity_id: EntityId) -> CallStatus:
            if entity_id in self.late:
                return CallStatus.TIMED_OUT
            return CallStatus.FAILED if entity_id in self.failing else CallStatus.EXECUTED

        outcomes = tuple(
            EntityOutcome(entity_id, call.service, status(entity_id))
            for call in action.calls
            for entity_id in call.entity_ids
        )
        return ExecutionReport(action.decision_id, outcomes, now, now)


class ScriptedPlanner:
    """An `UtterancePlanner` that answers from a queue of plans, misses and errors.

    Attributes:
        outcomes: What `plan` answers, first in, first out; an exception is raised instead.
        asked: Every (text, language, client id) it was asked to plan, in order.
    """

    def __init__(self, *outcomes: FastPathPlan | FastPathMiss | Exception) -> None:
        self.outcomes: list[FastPathPlan | FastPathMiss | Exception] = list(outcomes)
        self.asked: list[tuple[str, str, str]] = []

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        """Remember the sentence and answer with the next scripted outcome."""
        del snapshot
        self.asked.append((text, language, client.client_id))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeChallengeLedger:
    """A small honest `ChallengeLedger` and `EvidenceInbox`: the ports' promises, no telemetry.

    Attributes:
        pending: The open challenges, by id.
        waits: The `timeout_s` of every `wait_for_evidence` call, in order.
    """

    def __init__(
        self,
        clock: Clock,
        ids: IdSource,
        *,
        ttl_s: float = DEFAULT_CHALLENGE_TTL_S,
    ) -> None:
        self._clock = clock
        self._ids = ids
        self._ttl = timedelta(seconds=ttl_s)
        self._rounds: dict[ChallengeId, int] = {}
        self._evidence: dict[ChallengeId, Evidence] = {}
        self._press_again: set[ChallengeId] = set()
        self.pending: dict[ChallengeId, Challenge] = {}
        self.waits: list[float] = []

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Open a challenge; the client's previous one, if any, is superseded.

        As the real book: a live WITNESS challenge of another session (or none) stays, and this
        one raises `ChallengeBusyError`.
        """
        earlier = [c for c in self.pending.values() if c.binding.client_id == binding.client_id]
        now = self._clock.now()
        for open_one in earlier:
            asked_in = open_one.binding.session_id
            held = open_one.binding.kind is ConfirmationKind.WITNESS and open_one.deadline > now
            if held and (asked_in is None or asked_in != binding.session_id):
                raise ChallengeBusyError("a witness challenge is open")
        for stale in earlier:
            self.cancel(stale.challenge_id)
        now = self._clock.now()
        challenge_id = ChallengeId(self._ids.new_id())
        challenge = Challenge(challenge_id, binding, now, now + self._ttl, prompt)
        self.pending[challenge_id] = challenge
        self._rounds[challenge_id] = 0
        return challenge

    def retry(
        self, challenge_id: ChallengeId, client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
    ) -> Challenge:
        """Validate a retry against the binding and count the round."""
        challenge = self._live(challenge_id)
        binding = challenge.binding
        if (binding.client_id, binding.tool, binding.args_digest) != (client_id, tool, digest):
            raise ChallengeMismatchError("the retry does not fit the challenge")
        self._rounds[challenge_id] += 1
        if self._rounds[challenge_id] > MAX_CHALLENGE_ROUNDS:
            self.cancel(challenge_id)
            raise ChallengeRoundsExceededError("too many retries")
        return challenge

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        """Sleep on the clock until the time limit or the deadline, then say what is there.

        Unlike the real ledger, evidence offered DURING the wait is only seen at its end.
        """
        self.waits.append(timeout_s)
        challenge = self.pending.get(challenge_id)
        if challenge is None or challenge.is_expired(self._clock.now()):
            return False  # asked at the deadline, nothing counts: not even evidence it holds
        if challenge_id not in self._evidence:
            left = (challenge.deadline - self._clock.now()).total_seconds()
            await self._clock.sleep(min(timeout_s, left))
        return challenge_id in self._evidence and challenge_id in self.pending

    def offer(self, evidence: Evidence) -> bool:
        """Accept evidence for the client's pending WITNESS challenge, inside its window only."""
        for challenge in self.pending.values():
            binding = challenge.binding
            if (
                binding.client_id == evidence.client_id
                and binding.kind is ConfirmationKind.WITNESS
                and challenge.minted_at < evidence.observed_at < challenge.deadline
                and not challenge.is_expired(self._clock.now())  # handed in late proves nothing
            ):
                self._evidence[challenge.challenge_id] = evidence
                return True
        return False

    def debounced(self, press: DebouncedPress) -> None:
        """Owe the client's pending WITNESS challenge a "Press once more."; it confirms nothing."""
        for challenge in self.pending.values():
            binding = challenge.binding
            if binding.client_id == press.client_id and binding.kind is ConfirmationKind.WITNESS:
                self._press_again.add(challenge.challenge_id)

    def take_press_again(self, challenge_id: ChallengeId) -> bool:
        """Whether "Press once more." is owed; asking settles it."""
        owed = challenge_id in self._press_again
        self._press_again.discard(challenge_id)
        return owed

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        """Close the challenge for good and hand back its proof."""
        challenge = self._live(challenge_id)
        evidence = self._evidence.get(challenge_id)
        if challenge.binding.kind is ConfirmationKind.WITNESS and evidence is None:
            raise ChallengeMismatchError("a WITNESS challenge closes on evidence only")
        rounds = self._rounds[challenge_id]
        self.cancel(challenge_id)
        proof = evidence or SoftConfirmation(challenge_id, self._clock.now())
        return ConfirmedChallenge(challenge, proof, rounds)

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Forget a challenge; unknown ids are ignored."""
        self.pending.pop(challenge_id, None)
        self._rounds.pop(challenge_id, None)
        self._evidence.pop(challenge_id, None)
        self._press_again.discard(challenge_id)

    def _live(self, challenge_id: ChallengeId) -> Challenge:
        challenge = self.pending.get(challenge_id)
        if challenge is None:
            raise ChallengeUnknownError("no such pending challenge")
        if challenge.is_expired(self._clock.now()):
            self.cancel(challenge_id)
            raise ChallengeExpiredError("the deadline has passed")
        return challenge


class FakeConfirmedWords:
    """`ConfirmedWords` in two plain collections: the port's promises, unbounded."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._running: set[tuple[ClientId, IdempotencyKey, ArgsDigest]] = set()
        self._words: dict[tuple[ClientId, IdempotencyKey, ArgsDigest], tuple[str, float]] = {}

    @contextmanager
    def underway(self, client_id: ClientId, ref: ActuationRef) -> Generator[None]:
        """Remember that it runs, however the block is left."""
        call = (client_id, ref.idempotency_key, ref.args_digest)
        self._running.add(call)
        try:
            yield
        finally:
            self._running.discard(call)

    def keep_words(self, client_id: ClientId, ref: ActuationRef, answer: ToolEnvelope) -> None:
        """Keep the words for one replay window from now."""
        until = self._clock.monotonic() + REPLAY_WINDOW_S
        call = (client_id, ref.idempotency_key, ref.args_digest)
        self._words[call] = (answer.say or "I've already done that.", until)

    def told(self, client_id: ClientId, ref: ActuationRef) -> str | None:
        """That it is still running, or what it was answered."""
        call = (client_id, ref.idempotency_key, ref.args_digest)
        if call in self._running:
            return "I'm still working on that."
        words, until = self._words.get(call, (None, 0.0))
        return words if self._clock.monotonic() < until else None


class ScriptedWitnessSource:
    """A `WitnessSource` that answers from a queue, for tests of the witness watcher.

    Attributes:
        verdicts: What `examine` answers, first in, first out; None when the queue is empty.
        examined: Every event it was shown, in order.
    """

    def __init__(self, *verdicts: Evidence | DebouncedPress | None) -> None:
        self.verdicts: list[Evidence | DebouncedPress | None] = list(verdicts)
        self.examined: list[StateChanged] = []

    @property
    def kind(self) -> EvidenceKind:
        """The one kind of evidence v0.1 knows."""
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | DebouncedPress | None:
        """Remember the event and answer with the next scripted verdict."""
        del clients, snapshot
        self.examined.append(event)
        return self.verdicts.pop(0) if self.verdicts else None

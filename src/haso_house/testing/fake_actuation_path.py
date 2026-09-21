"""Doubles of the actuation path.

A fixed house view and a simple lookup, a scripted policy, a recording runner and a scripted
planner, a small honest challenge ledger and a scripted witness source.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from haso_house.domain import (
    DEFAULT_CHALLENGE_TTL_S,
    MAX_CHALLENGE_ROUNDS,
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
    PolicyExplanation,
    ProposedAction,
    Resolution,
    ResolutionStatus,
    SoftConfirmation,
    StateChanged,
    TargetSelector,
)
from haso_house.ports import (
    ChallengeExpiredError,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    Clock,
    HouseNotSyncedError,
    IdSource,
)

# ------------------------------------------------------------------------------------------------
# Test doubles for the two read-side ports of the actuation path: the mirror and the resolver.
# ------------------------------------------------------------------------------------------------


class StaticHouseView:
    """A `HouseView` that serves whatever snapshot the test hands it; None means "not synced".

    Attributes:
        taken: How many snapshots were handed out, to assert that a confirmation took a NEW one.
    """

    def __init__(self, snapshot: HouseSnapshot | None) -> None:
        self._snapshot = snapshot
        self.taken = 0

    @property
    def is_synced(self) -> bool:
        """True while a snapshot is set."""
        return self._snapshot is not None

    def snapshot(self) -> HouseSnapshot:
        """Return the current snapshot, or raise as an unsynced mirror does."""
        if self._snapshot is None:
            raise HouseNotSyncedError("the static house view has no snapshot")
        self.taken += 1
        return self._snapshot

    def replace(self, snapshot: HouseSnapshot | None) -> None:
        """Swap the snapshot, as a resync would (None: the link went down)."""
        self._snapshot = snapshot


class SimpleLookup:
    """A `TargetLookup` without any language: explicit ids, exact area ids, exact names.

    Enough for the tests of whatever USES a resolver. It follows the port's rules (an absent area
    is the caller's own, `*` is the whole house, nothing is ever truncated) but knows no aliases
    and no fuzzy matching; those are the real resolver's job and are tested there.
    """

    def resolve(
        self, selector: TargetSelector, client: Client, snapshot: HouseSnapshot
    ) -> Resolution:
        """Resolve explicit ids, or every entity of an area that fits domain and name."""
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


# ------------------------------------------------------------------------------------------------
# Scripted doubles for the deciding half of the actuation path: policy, executor, planner.
# ------------------------------------------------------------------------------------------------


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

    def readable(self, client: Client, entities: Sequence[Entity]) -> tuple[Entity, ...]:
        """Let everything through except the ids in `unreadable`."""
        del client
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
        error: When set, `execute` raises it (an `IdempotencyConflictError`, say).
    """

    def __init__(self, clock: Clock, failing: Iterable[EntityId] = ()) -> None:
        self._clock = clock
        self.executed: list[ApprovedAction] = []
        self.failing: set[EntityId] = set(failing)
        self.error: Exception | None = None

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        """Remember the action and build the report a real run would have produced."""
        if self.error is not None:
            raise self.error
        self.executed.append(action)
        now = self._clock.now()
        outcomes = tuple(
            EntityOutcome(
                entity_id,
                call.service,
                CallStatus.FAILED if entity_id in self.failing else CallStatus.EXECUTED,
            )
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


# ------------------------------------------------------------------------------------------------
# A small, honest challenge ledger, and a scripted witness source.
#
# `FakeChallengeLedger` keeps the promises of the `ChallengeLedger` and `EvidenceInbox` ports (one
# pending challenge per client, the deadline as the only authority, single use, a WITNESS
# challenge closes only on evidence it accepted itself) with none of the production ledger's
# telemetry. It exists so that the use cases can be tested before `haso_house.challenges` is. The
# tests of the real `ChallengeBook` remain the authority on the fine print.
# ------------------------------------------------------------------------------------------------


class FakeChallengeLedger:
    """The test double for `ChallengeLedger` and `EvidenceInbox`.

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
        max_rounds: int = MAX_CHALLENGE_ROUNDS,
    ) -> None:
        self._clock = clock
        self._ids = ids
        self._ttl = timedelta(seconds=ttl_s)
        self._max_rounds = max_rounds
        self._rounds: dict[ChallengeId, int] = {}
        self._evidence: dict[ChallengeId, Evidence] = {}
        self.pending: dict[ChallengeId, Challenge] = {}
        self.waits: list[float] = []

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Open a challenge; the client's previous one, if any, is superseded."""
        for stale in [c for c in self.pending.values() if c.binding.client_id == binding.client_id]:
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
        if self._rounds[challenge_id] > self._max_rounds:
            self.cancel(challenge_id)
            raise ChallengeRoundsExceededError("too many retries")
        return challenge

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        """Sleep on the clock until the time limit or the deadline, then say what is there.

        Simpler than the real ledger: evidence offered DURING the wait is only seen at its end,
        also when that end is the deadline (so a test can reach a `consume` that finds it passed).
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

    def _live(self, challenge_id: ChallengeId) -> Challenge:
        challenge = self.pending.get(challenge_id)
        if challenge is None:
            raise ChallengeUnknownError("no such pending challenge")
        if challenge.is_expired(self._clock.now()):
            self.cancel(challenge_id)
            raise ChallengeExpiredError("the deadline has passed")
        return challenge


class ScriptedWitnessSource:
    """A `WitnessSource` that answers from a queue, for tests of the witness watcher.

    Attributes:
        verdicts: What `examine` answers, first in, first out; None when the queue is empty.
        examined: Every event it was shown, in order.
    """

    def __init__(self, *verdicts: Evidence | None) -> None:
        self.verdicts: list[Evidence | None] = list(verdicts)
        self.examined: list[StateChanged] = []

    @property
    def kind(self) -> EvidenceKind:
        """The one kind of evidence v0.1 knows."""
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        """Remember the event and answer with the next scripted verdict."""
        del clients, snapshot
        self.examined.append(event)
        return self.verdicts.pop(0) if self.verdicts else None

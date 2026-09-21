"""Scripted doubles for the deciding half of the actuation path: policy, executor, planner.

Each answers from a queue the test fills and remembers what it was asked, so a use-case test can
state "policy says X, then the runner reports Y" without a policy engine or an executor existing.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from haso_house.domain.approved import ActuationRef, ApprovedAction
from haso_house.domain.clients import Client
from haso_house.domain.decisions import Decision, PolicyExplanation, ProposedAction
from haso_house.domain.entities import Entity
from haso_house.domain.evidence import ConfirmationProof
from haso_house.domain.execution import CallStatus, EntityOutcome, ExecutionReport
from haso_house.domain.ids import EntityId
from haso_house.domain.recognition import FastPathMiss, FastPathPlan
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.clock import Clock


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

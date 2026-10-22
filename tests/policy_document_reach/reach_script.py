"""Scripts a `ScriptedPolicy` for the reach generator without hard-coding its question order.

`ScriptedPolicy` answers from a queue, first in, first out, and the generator asks hundreds of
questions about Elm Cottage. A test says what it cares about ("turning the kitchen ceiling on is
key-alone") as a table keyed by question; everything else is refused. The generator is run once
against a rehearsal policy that refuses everything, only to learn which questions it asks and in
which order, and the real queue is laid out to match. A test that then finds the queue EMPTY has
also shown that the generator asks the same questions in the same order every time.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from haso_house.domain import (
    ActionKind,
    Client,
    ConfirmationKind,
    DecisionOutcome,
    EntityAction,
    EntityId,
    EntityVerdict,
    HouseService,
    HouseSnapshot,
    LookPart,
    NumericClamp,
    PolicyDocument,
    PolicyExplanation,
    ProposedAction,
    ReachEntry,
    ReasonCode,
    RoutineRun,
    Tier,
    VerdictRule,
)
from haso_house.policy import KeyAloneReach
from haso_house.testing import ScriptedPolicy, SequentialIdSource

type Question = tuple[str, str, ActionKind | LookPart | None]
"""(client id, entity id or routine id, what is asked): an action kind; for `set_light`, which
ONE part of a look it is asked with; None for a routine."""

type Answers = dict[Question, PolicyExplanation]
"""What a test scripts: the answer to each question it cares about."""

REFUSED = PolicyExplanation(
    DecisionOutcome.REFUSED, None, ReasonCode.OUT_OF_SCOPE, None, verdicts=(), policy_serial=7
)


def question_of(proposal: ProposedAction) -> Question:
    """Name the question a proposal puts, in the form the answer tables are keyed by."""
    work = proposal.work
    if isinstance(work, RoutineRun):
        return (proposal.client.client_id, work.routine, None)
    assert isinstance(work, EntityAction), "the generator asks through act and run_routine only"
    (entity,) = work.entities
    if work.look is not None:  # asked about part by part: the question is named by its part
        (part,) = work.look.parts
        return (proposal.client.client_id, entity.entity_id, part)
    return (proposal.client.client_id, entity.entity_id, work.kind)


def within_reach(
    entity_id: EntityId,
    rule: VerdictRule,
    *services: HouseService,
    clamp: NumericClamp | None = None,
    soft: bool = False,
    left_out: frozenset[LookPart] = frozenset(),
) -> PolicyExplanation:
    """A KEY_ALONE answer: approved, or (with `soft`) allowed once the client itself says yes.

    `left_out` is what the light could not take of a look it was asked about.
    """
    return PolicyExplanation(
        outcome=DecisionOutcome.NEEDS_CONFIRMATION if soft else DecisionOutcome.APPROVED,
        tier=Tier.KEY_ALONE,
        reason=ReasonCode.SOFT_CONFIRMATION_REQUIRED if soft else None,
        confirmation=ConfirmationKind.SOFT if soft else None,
        verdicts=(EntityVerdict(entity_id, Tier.KEY_ALONE, rule, clamp=clamp),),
        policy_serial=7,
        services=services,
        left_out={entity_id: left_out} if left_out else {},
    )


def scripted(
    answers: Mapping[Question, PolicyExplanation],
    clients: Sequence[Client],
    document: PolicyDocument,
    snapshot: HouseSnapshot,
) -> ScriptedPolicy:
    """Return a policy whose queue answers `answers` where asked and refuses everything else."""
    rehearsal = ScriptedPolicy()
    asked_per_entity = len(ActionKind) + 1  # `set_light` is asked about twice: a white, a colour
    most = len(clients) * (len(snapshot.entities) * asked_per_entity + len(document.routines))
    rehearsal.explanations = [REFUSED] * most
    KeyAloneReach(rehearsal, SequentialIdSource()).generate(clients, document, snapshot)
    asked = [question_of(proposal) for proposal in rehearsal.explained]
    never_asked = set(answers) - set(asked)
    assert not never_asked, f"the generator never asks {never_asked}"

    policy = ScriptedPolicy()
    policy.explanations = [answers.get(question, REFUSED) for question in asked]
    return policy


def generate_with(
    answers: Mapping[Question, PolicyExplanation],
    clients: Sequence[Client],
    document: PolicyDocument,
    snapshot: HouseSnapshot,
) -> tuple[tuple[ReachEntry, ...], ScriptedPolicy]:
    """Generate against a policy scripted with `answers`; return the list and the policy."""
    policy = scripted(answers, clients, document, snapshot)
    entries = KeyAloneReach(policy, SequentialIdSource()).generate(clients, document, snapshot)
    assert policy.explanations == [], "the second run asked fewer questions than the rehearsal"
    return entries, policy

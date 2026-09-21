"""The scripted doubles of the policy engine, the executor and the fast-path planner."""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.decisions import (
    Approved,
    DecisionOutcome,
    EntityAction,
    PolicyExplanation,
    ProposedAction,
    Refused,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import DecisionId, EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathMiss, FastPathPlan
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.actuation_path import (
    ActionRunner,
    IdempotencyConflictError,
    PolicyDecider,
    PolicyExplainer,
    UtterancePlanner,
)
from haso_house.ports.ha_link import HouseUnavailableError
from haso_house.testing.builders import (
    actuation_ref,
    approval_authority,
    approved_action,
    clean_claims,
)
from haso_house.testing.elm_cottage import Elm, elm_snapshot, kitchen_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.scripted_policy import RecordingRunner, ScriptedPlanner, ScriptedPolicy

CLOCK = FakeClock()
SNAPSHOT = elm_snapshot(CLOCK)
CEILING = SNAPSHOT.entities[Elm.kitchen_ceiling]
COUNTER = SNAPSHOT.entities[EntityId("light.kitchen_counter")]
PROPOSAL = ProposedAction(
    DecisionId("decision-1"),
    kitchen_node(),
    EntryPoint.ACT,
    clean_claims(),
    session_tainted=False,
    work=EntityAction(ActionKind.TURN_ON, (CEILING,)),
)
LIGHTS_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING.entity_id, COUNTER.entity_id))


def test_the_scripted_policy_answers_in_order_and_remembers_the_questions() -> None:
    refusal = Refused(PROPOSAL.decision_id, ReasonCode.OUT_OF_SCOPE)
    policy = ScriptedPolicy(refusal)
    decider: PolicyDecider = policy
    ref = actuation_ref()

    assert decider.evaluate(PROPOSAL, ref, SNAPSHOT) is refusal
    assert decider.serial == 7
    (asked,) = policy.evaluations
    assert (asked.proposal, asked.ref, asked.snapshot, asked.proof) == (
        PROPOSAL,
        ref,
        SNAPSHOT,
        None,
    )
    with pytest.raises(IndexError):
        decider.evaluate(PROPOSAL, ref, SNAPSHOT)


def test_the_scripted_policy_hides_what_a_test_marks_unreadable() -> None:
    policy = ScriptedPolicy()
    policy.unreadable.add(COUNTER.entity_id)

    assert policy.readable(kitchen_node(), (CEILING, COUNTER)) == (CEILING,)


def test_the_scripted_policy_explains_without_being_able_to_approve() -> None:
    policy = ScriptedPolicy()
    explainer: PolicyExplainer = policy
    explanation = PolicyExplanation(
        DecisionOutcome.REFUSED, None, ReasonCode.NEVER_TIER, None, (), 7
    )
    policy.explanations.append(explanation)

    assert explainer.explain(PROPOSAL, SNAPSHOT) is explanation
    assert policy.explained == [PROPOSAL]


async def test_the_recording_runner_reports_every_entity_and_calls_nothing() -> None:
    _, minter = approval_authority()
    action = approved_action(minter, (LIGHTS_ON,))
    runner = RecordingRunner(CLOCK, failing=(COUNTER.entity_id,))
    port: ActionRunner = runner

    report = await port.execute(action)

    assert runner.executed == [action]
    assert report.decision_id == action.decision_id
    assert report.executed_ids == (CEILING.entity_id,)
    assert report.failed_ids == (COUNTER.entity_id,)
    assert Approved(action).action is action


async def test_the_recording_runner_can_raise_what_a_real_one_would() -> None:
    _, minter = approval_authority()
    runner = RecordingRunner(CLOCK)
    runner.error = IdempotencyConflictError("the key was used with other arguments")

    with pytest.raises(IdempotencyConflictError):
        await runner.execute(approved_action(minter, (LIGHTS_ON,)))
    assert runner.executed == []


async def test_the_scripted_planner_answers_plans_misses_and_house_errors() -> None:
    plan = FastPathPlan("HassTurnOn", ActionKind.TURN_ON, (CEILING,))
    miss = FastPathMiss(ReasonCode.NOT_RECOGNISED)
    planner = ScriptedPlanner(plan, miss, HouseUnavailableError("down"))
    port: UtterancePlanner = planner

    assert await port.plan("kitchen lights on", "en-GB", kitchen_node(), SNAPSHOT) is plan
    assert await port.plan("what a day", "en-GB", kitchen_node(), SNAPSHOT) is miss
    with pytest.raises(HouseUnavailableError):
        await port.plan("kitchen lights on", "en-GB", kitchen_node(), SNAPSHOT)
    assert planner.asked[0] == ("kitchen lights on", "en-GB", "kitchen-node")

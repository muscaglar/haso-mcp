"""`policy_explain` at its edges: a sentence that cannot be asked, and a client that cannot call.

Both are expected conditions, so both are ANSWERS: a call that was admitted is concluded, exactly
once, whatever the hypothetical question turned out to be.
"""

from __future__ import annotations

import pytest

from haso_house.domain.actions import MAX_UTTERANCE_LENGTH, ActionKind, TargetSelector
from haso_house.domain.clients import Client, ClientKind
from haso_house.domain.decisions import (
    DecisionOutcome,
    EntityVerdict,
    PolicyExplanation,
    VerdictRule,
)
from haso_house.domain.diagnostics import ExplainedAction, ExplainRequest
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import RecogniseSentence
from haso_house.domain.ids import AreaId, ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathMiss, FastPathPlan
from haso_house.domain.scopes import Scope
from haso_house.domain.services import HouseService
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import client_entry, clients_document
from haso_house.testing.elm_cottage import LOUNGE_NODE_KEY, Elm
from haso_house.testing.static_house import SimpleLookup
from haso_house.usecases.operator import ExplainService
from tests.usecases_operator.rig import Bench, bench, detail_of, wire_text

EXPLAIN = EntryPoint.POLICY_EXPLAIN
KITCHEN = ClientId("kitchen-node")
WOULD_RUN = PolicyExplanation(
    outcome=DecisionOutcome.APPROVED,
    tier=Tier.KEY_ALONE,
    reason=None,
    confirmation=None,
    verdicts=(EntityVerdict(Elm.kitchen_ceiling, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_AREA),),
    policy_serial=7,
    services=(HouseService.LIGHT_TURN_ON,),
)


class StrictPlanner:
    """An `UtterancePlanner` that builds the request the real recogniser builds: it validates."""

    def __init__(self) -> None:
        self.recognised: list[RecogniseSentence] = []

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        del client, snapshot
        self.recognised.append(RecogniseSentence(text, language))
        return FastPathMiss(ReasonCode.NOT_RECOGNISED)


def _explainer_over(rig: Bench, planner: StrictPlanner) -> ExplainService:
    return ExplainService(
        rig.guard, rig.view, rig.clients, SimpleLookup(), planner, rig.policy, rig.ids,
        rig.telemetry, rig.clock,
    )  # fmt: skip


@pytest.mark.parametrize(
    "utterance", ["", "   ", "\n\t", "x" * (MAX_UTTERANCE_LENGTH + 1)], ids=repr
)
async def test_a_sentence_nobody_could_have_said_is_refused_before_anything_is_looked_at(
    utterance: str,
) -> None:
    rig = bench()
    planner = StrictPlanner()
    explainer = _explainer_over(rig, planner)

    answer = await explainer.explain(rig.ctx(EXPLAIN), ExplainRequest(KITCHEN, utterance=utterance))

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.INVALID_ARGUMENTS)
    assert (planner.recognised, rig.ids.minted, rig.view.taken) == ([], [], 0)
    assert len(rig.guard.admitted) == 1
    assert [conclusion.envelope for conclusion in rig.guard.concluded] == [answer]


async def test_the_longest_sentence_a_node_may_send_can_be_explained() -> None:
    rig = bench()
    planner = StrictPlanner()
    explainer = _explainer_over(rig, planner)
    request = ExplainRequest(KITCHEN, utterance="x" * MAX_UTTERANCE_LENGTH)

    answer = await explainer.explain(rig.ctx(EXPLAIN), request)

    assert (answer.status, answer.reason) == (EnvelopeStatus.MISS, ReasonCode.NOT_RECOGNISED)
    assert len(planner.recognised) == 1


async def test_a_sentence_the_planners_own_types_turn_down_is_an_answer_and_not_a_crash() -> None:
    rig = bench()
    rig.planner.outcomes.append(InvalidValueError("language 'klingon' is not a BCP 47 tag"))
    request = ExplainRequest(KITCHEN, utterance="turn on the lights", language="klingon")

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), request)

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.INVALID_ARGUMENTS)
    assert "klingon" not in wire_text(answer)
    assert [conclusion.envelope for conclusion in rig.guard.concluded] == [answer]
    assert rig.policy.explained == []


def _kitchen_ceiling_on(client_id: str) -> ExplainRequest:
    targets = TargetSelector(entity_ids=(Elm.kitchen_ceiling,))
    return ExplainRequest(ClientId(client_id), action=ExplainedAction(ActionKind.TURN_ON, targets))


@pytest.mark.parametrize(
    ("client_id", "admission"),
    [
        ("kitchen-node", None),
        ("retired-node", "client_suspended"),
        ("laptop", "scope_missing"),
        ("house-automations", "scope_missing"),
    ],
)
async def test_an_explanation_says_when_the_client_could_not_have_called_at_all(
    client_id: str, admission: str | None
) -> None:
    rig = bench()
    rig.policy.explanations.append(WOULD_RUN)

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), _kitchen_ceiling_on(client_id))

    # Policy alone would approve: only `admission` tells a stolen, suspended node from a live one.
    detail = detail_of(answer)
    assert (detail["outcome"], detail["admission"]) == ("approved", admission)


async def test_a_voice_key_that_opens_reads_only_could_not_have_asked_to_act() -> None:
    rig = bench()
    display = Client(
        ClientId("hall-display"), ClientKind.VOICE, frozenset({Scope.HOUSE_READ}), AreaId("hallway")
    )
    rig.clients.replace(clients_document(client_entry(display, LOUNGE_NODE_KEY)))
    rig.policy.explanations.append(WOULD_RUN)

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), _kitchen_ceiling_on("hall-display"))

    assert detail_of(answer)["admission"] == "scope_missing"


async def test_a_miss_says_so_too() -> None:
    rig = bench()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))
    request = ExplainRequest(ClientId("retired-node"), utterance="open the pod bay doors")

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), request)

    assert answer.detail == {"fast_path": "not_recognised", "admission": "client_suspended"}

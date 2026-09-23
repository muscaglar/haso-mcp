"""`policy_explain` at its edges: a sentence that cannot be asked, a client that cannot call, and a
house that cannot answer.

All are expected conditions, so all are ANSWERS: a call that was admitted is concluded, exactly
once, and a planner that never answers is given up on and cleaned up after.
"""

from __future__ import annotations

import asyncio

from haso_house.domain import (
    MAX_UTTERANCE_LENGTH,
    ActionKind,
    Client,
    ClientId,
    EntryPoint,
    EnvelopeStatus,
    ExplainedAction,
    ExplainRequest,
    FastPathMiss,
    FastPathPlan,
    HouseSnapshot,
    InvalidValueError,
    ReasonCode,
    RecogniseSentence,
    TargetSelector,
)
from haso_house.testing import SimpleLookup
from haso_house.usecases import ExplainService
from tests.usecases_operator.rig import Bench, bench, finished, wire_text

EXPLAIN = EntryPoint.POLICY_EXPLAIN
KITCHEN = ClientId("kitchen-node")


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


async def test_a_miss_says_so_too() -> None:
    rig = bench()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))
    request = ExplainRequest(ClientId("retired-node"), utterance="open the pod bay doors")

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), request)

    assert answer.detail == {"fast_path": "not_recognised", "admission": "client_suspended"}


SENTENCE = "set the lounge heating to twenty three"


def lights_on(*, area: str) -> ExplainRequest:
    targets = TargetSelector(area=area, domain="light")
    return ExplainRequest(KITCHEN, action=ExplainedAction(ActionKind.TURN_ON, targets))


async def test_an_unsynced_house_cannot_be_explained() -> None:
    rig = bench(synced=False)

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="kitchen"))

    assert (answer.status, answer.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_NOT_SYNCED,
    )
    assert rig.telemetry.events == []


class StuckPlanner:
    """An `UtterancePlanner` without a time limit of its own."""

    def __init__(self, rig: Bench) -> None:
        self._clock = rig.clock
        self.abandoned = False

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        del text, language, client, snapshot
        try:
            await self._clock.sleep(3600)
        except asyncio.CancelledError:
            self.abandoned = True
            raise
        return FastPathMiss(ReasonCode.NOT_RECOGNISED)


async def test_a_planner_that_never_answers_is_given_up_on_and_cleaned_up() -> None:
    rig = bench()
    planner = StuckPlanner(rig)
    explainer = ExplainService(
        rig.guard, rig.view, rig.clients, SimpleLookup(), planner, rig.policy, rig.ids,
        rig.telemetry, rig.clock,
    )  # fmt: skip

    call = asyncio.ensure_future(
        explainer.explain(rig.ctx(EXPLAIN), ExplainRequest(KITCHEN, utterance=SENTENCE))
    )
    await rig.clock.advance(20)

    assert (await finished(call)).reason is ReasonCode.HOUSE_UNAVAILABLE
    assert planner.abandoned
    assert rig.clock.sleepers == 0

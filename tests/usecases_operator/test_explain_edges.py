"""`policy_explain` at its edges: a sentence that cannot be asked, a client that cannot call, and a
house that cannot answer.

All are expected conditions, so all are ANSWERS: a call that was admitted is concluded, exactly
once, and a planner that never answers is given up on and cleaned up after.
"""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import (
    MAX_UTTERANCE_LENGTH,
    ActionKind,
    AreaId,
    Client,
    ClientId,
    ClientKind,
    DecisionOutcome,
    EntityVerdict,
    EntryPoint,
    EnvelopeStatus,
    ExplainedAction,
    ExplainRequest,
    FastPathMiss,
    FastPathPlan,
    HouseService,
    HouseSnapshot,
    InvalidValueError,
    PolicyExplanation,
    ReasonCode,
    RecogniseSentence,
    Scope,
    TargetSelector,
    Tier,
    VerdictRule,
)
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseUnavailableError,
)
from haso_house.testing import LOUNGE_NODE_KEY, Elm, SimpleLookup, client_entry, clients_document
from haso_house.usecases import ExplainService
from tests.usecases_operator.rig import Bench, bench, detail_of, finished, wire_text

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


@pytest.mark.parametrize(
    "error",
    [HouseUnavailableError("down"), HaRequestFailedError("unknown_error"), HaRequestTimeoutError()],
    ids=["disconnected", "refused", "timed-out"],
)
async def test_a_house_that_cannot_recognise_the_sentence_is_unavailable(
    error: HouseError,
) -> None:
    rig = bench()
    rig.planner.outcomes.append(error)

    answer = await rig.explainer.explain(
        rig.ctx(EXPLAIN), ExplainRequest(KITCHEN, utterance=SENTENCE)
    )

    assert (answer.status, answer.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_UNAVAILABLE,
    )
    assert [conclusion.envelope for conclusion in rig.guard.concluded] == [answer]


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

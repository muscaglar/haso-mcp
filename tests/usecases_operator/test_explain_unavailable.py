"""`policy_explain` when the house cannot answer: unavailable, bounded, and cleaned up after."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.actions import ActionKind, TargetSelector
from haso_house.domain.clients import Client
from haso_house.domain.diagnostics import ExplainedAction, ExplainRequest
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.ids import ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathMiss, FastPathPlan
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.ha_link import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseUnavailableError,
)
from haso_house.testing.static_house import SimpleLookup
from haso_house.usecases.operator import READ_LIMIT_S, ExplainService
from tests.usecases_operator.rig import Bench, bench, finished

EXPLAIN = EntryPoint.POLICY_EXPLAIN
KITCHEN = ClientId("kitchen-node")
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
    await rig.clock.advance(READ_LIMIT_S)

    assert (await finished(call)).reason is ReasonCode.HOUSE_UNAVAILABLE
    assert planner.abandoned
    assert rig.clock.sleepers == 0

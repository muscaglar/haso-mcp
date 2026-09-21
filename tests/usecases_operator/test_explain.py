"""`policy_explain`: asks policy as a named client on a clean turn, describes, and never acts."""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind, TargetSelector
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.clients import Client
from haso_house.domain.decisions import (
    DecisionOutcome,
    EntityAction,
    EntityVerdict,
    PolicyExplanation,
    ProposedAction,
    ValueAdjustment,
    VerdictRule,
)
from haso_house.domain.diagnostics import ExplainedAction, ExplainRequest
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ha_requests import CallService, RecogniseSentence
from haso_house.domain.ids import ClientId, EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import (
    FastPathMiss,
    FastPathPlan,
    Recognition,
    RecognitionSource,
)
from haso_house.domain.services import HouseService
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.tiers import Tier
from haso_house.domain.turn import TurnClaims
from haso_house.ports.actuation_path import PolicyExplainer
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.testing.elm_cottage import Elm, elm_policy, kitchen_node
from haso_house.testing.static_house import SimpleLookup
from haso_house.testing.unchecked_ha import UncheckedHa
from haso_house.usecases.operator import ExplainService
from tests.usecases_operator.rig import Bench, bench, detail_of

EXPLAIN = EntryPoint.POLICY_EXPLAIN
KITCHEN = ClientId("kitchen-node")
LOUNGE_LIGHTS = ("light.lounge_ceiling", "light.lounge_lamp", "light.lounge_shelf")
SENTENCE = "set the lounge heating to twenty three"

WOULD_RUN = PolicyExplanation(
    outcome=DecisionOutcome.APPROVED,
    tier=Tier.KEY_ALONE,
    reason=None,
    confirmation=None,
    verdicts=(EntityVerdict(Elm.kitchen_ceiling, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_AREA),),
    policy_serial=7,
    services=(HouseService.LIGHT_TURN_ON,),
)


def lights_on(*, area: str | None = None, entity_ids: tuple[EntityId, ...] = ()) -> ExplainRequest:
    targets = TargetSelector(entity_ids=entity_ids, area=area, domain="light" if area else None)
    return ExplainRequest(KITCHEN, action=ExplainedAction(ActionKind.TURN_ON, targets))


def asked_of(rig: Bench) -> ProposedAction:
    (proposal,) = rig.policy.explained
    return proposal


async def test_an_unknown_client_is_refused_before_anything_is_looked_at() -> None:
    rig = bench()
    request = ExplainRequest(ClientId("garden-node"), utterance="turn on the lights")

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), request)

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.UNKNOWN_CLIENT)
    assert rig.policy.explained == []
    assert rig.planner.asked == []
    assert rig.ids.minted == []


async def test_an_action_is_resolved_as_the_named_client_and_then_explained() -> None:
    rig = bench()
    rig.policy.explanations.append(WOULD_RUN)

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="lounge"))

    assert answer.status is EnvelopeStatus.OK
    proposal = asked_of(rig)
    assert proposal.client == kitchen_node()
    assert proposal.tool is EntryPoint.ACT
    assert proposal.decision_id == "id-1"
    assert isinstance(proposal.work, EntityAction)
    assert proposal.work.kind is ActionKind.TURN_ON
    assert tuple(entity.entity_id for entity in proposal.work.entities) == LOUNGE_LIGHTS
    assert proposal.work.named_ids == frozenset()
    assert rig.planner.asked == []


async def test_an_absent_area_means_the_named_clients_room_not_the_operators() -> None:
    rig = bench()
    rig.policy.explanations.append(WOULD_RUN)
    here = ExplainRequest(
        KITCHEN, action=ExplainedAction(ActionKind.TURN_OFF, TargetSelector(domain="light"))
    )

    await rig.explainer.explain(rig.ctx(EXPLAIN), here)

    work = asked_of(rig).work
    assert isinstance(work, EntityAction)
    assert {entity.area_id for entity in work.entities} == {"kitchen"}


async def test_ids_the_question_wrote_out_are_passed_on_as_named() -> None:
    rig = bench()
    rig.policy.explanations.append(WOULD_RUN)
    request = lights_on(entity_ids=(Elm.front_door, Elm.kitchen_ceiling))

    await rig.explainer.explain(rig.ctx(EXPLAIN), request)

    work = asked_of(rig).work
    assert isinstance(work, EntityAction)
    assert work.named_ids == {Elm.front_door, Elm.kitchen_ceiling}


async def test_the_question_is_asked_as_a_clean_turn_that_began_with_a_wake_word() -> None:
    rig = bench()
    rig.policy.explanations.append(WOULD_RUN)

    await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="kitchen"))

    proposal = asked_of(rig)
    assert proposal.claims == TurnClaims.attended()
    assert (proposal.claims.wake_word, proposal.claims.tainted) == (True, False)
    assert proposal.session_tainted is False


async def test_the_detail_is_the_documented_shape_with_rule_ids_clamp_ids_and_adjustment() -> None:
    rig = bench()
    heating = elm_policy().clamps[0]
    rig.policy.explanations.append(
        PolicyExplanation(
            outcome=DecisionOutcome.NEEDS_CONFIRMATION,
            tier=Tier.WITNESS,
            reason=ReasonCode.WITNESS_REQUIRED,
            confirmation=ConfirmationKind.WITNESS,
            verdicts=(
                EntityVerdict(
                    Elm.lounge_thermostat, Tier.WITNESS, VerdictRule.WITNESS_SCOPE, clamp=heating
                ),
                EntityVerdict(Elm.front_door, Tier.NEVER, VerdictRule.NEVER_RULE, rule_id="lock"),
                EntityVerdict(Elm.server_rack, None, VerdictRule.OUT_OF_SCOPE),
            ),
            policy_serial=7,
            services=(HouseService.CLIMATE_SET_TEMPERATURE,),
            adjustment=ValueAdjustment("elm.heating", requested=25.0, applied=21.0),
        )
    )

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="lounge"))

    assert detail_of(answer) == {
        "outcome": "needs_confirmation",
        "tier": "witness",
        "reason": "witness_required",
        "confirmation": "witness",
        "admission": None,
        "services": ["climate.set_temperature"],
        "verdicts": [
            {
                "entity_id": "climate.lounge_thermostat",
                "tier": "witness",
                "rule": "witness_scope",
                "clamp_id": "elm.heating",
            },
            {
                "entity_id": "lock.front_door",
                "tier": "never",
                "rule": "never_rule",
                "rule_id": "lock",
            },
            {"entity_id": "switch.server_rack", "tier": None, "rule": "out_of_scope"},
        ],
        "adjustment": {"clamp_id": "elm.heating", "requested": 25.0, "applied": 21.0},
        "policy_serial": 7,
    }


async def test_an_operator_is_told_the_true_reason_out_of_scope_included() -> None:
    rig = bench()
    rig.policy.explanations.append(
        PolicyExplanation(
            outcome=DecisionOutcome.REFUSED,
            tier=None,
            reason=ReasonCode.OUT_OF_SCOPE,
            confirmation=None,
            verdicts=(EntityVerdict(Elm.server_rack, None, VerdictRule.OUT_OF_SCOPE),),
            policy_serial=7,
        )
    )

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="study"))

    detail = detail_of(answer)
    assert (detail["outcome"], detail["reason"], detail["tier"]) == (
        "refused",
        "out_of_scope",
        None,
    )
    assert (detail["services"], detail["confirmation"]) == ([], None)
    assert "adjustment" not in detail


async def test_an_utterance_is_planned_with_its_language_and_then_explained() -> None:
    rig = bench()
    thermostat = rig.view.snapshot().entities[Elm.lounge_thermostat]
    rig.planner.outcomes.append(
        FastPathPlan("HassClimateSetTemperature", ActionKind.SET_TEMPERATURE, (thermostat,), 23.0)
    )
    rig.policy.explanations.append(WOULD_RUN)
    request = ExplainRequest(KITCHEN, utterance=SENTENCE, language="en-GB")

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), request)

    assert rig.planner.asked == [(SENTENCE, "en-GB", "kitchen-node")]
    proposal = asked_of(rig)
    assert proposal.tool is EntryPoint.HANDLE_UTTERANCE
    assert proposal.work == EntityAction(ActionKind.SET_TEMPERATURE, (thermostat,), 23.0)
    # The sentence is the transcript, so a clamp's "stated" bound is judged as it would be.
    assert proposal.claims == TurnClaims.attended(SENTENCE)
    assert detail_of(answer)["intent"] == "HassClimateSetTemperature"


@pytest.mark.parametrize(
    "reason", [ReasonCode.NOT_RECOGNISED, ReasonCode.NOT_ACTIONABLE, ReasonCode.NO_MATCH]
)
async def test_a_sentence_the_fast_path_would_miss_is_reported_in_detail(
    reason: ReasonCode,
) -> None:
    rig = bench()
    rig.planner.outcomes.append(FastPathMiss(reason))

    answer = await rig.explainer.explain(
        rig.ctx(EXPLAIN), ExplainRequest(KITCHEN, utterance="open the pod bay doors")
    )

    assert (answer.status, answer.reason) == (EnvelopeStatus.MISS, reason)
    assert answer.detail == {"fast_path": reason.value, "admission": None}
    assert rig.policy.explained == []


async def test_targets_that_do_not_resolve_are_a_miss_that_says_why() -> None:
    rig = bench()

    no_area = await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="attic"))
    no_entity = await rig.explainer.explain(
        rig.ctx(EXPLAIN), lights_on(entity_ids=(EntityId("light.attic"),))
    )

    assert (no_area.status, no_area.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert no_area.detail == {"resolution": "unknown_area", "admission": None}
    assert no_entity.detail == {"resolution": "unknown_entity", "admission": None}
    assert rig.policy.explained == []


async def test_an_action_that_names_nothing_is_refused_as_invalid() -> None:
    rig = bench()
    nothing = ExplainRequest(KITCHEN, action=ExplainedAction(ActionKind.TURN_ON, TargetSelector()))

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), nothing)

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.INVALID_ARGUMENTS)


async def test_an_explanation_is_admitted_and_concluded_once_as_policy_explain() -> None:
    rig = bench()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))
    said_the_adapter = rig.ctx(EntryPoint.ACT)

    answer = await rig.explainer.explain(
        said_the_adapter, ExplainRequest(KITCHEN, utterance="open the pod bay doors")
    )

    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [(EXPLAIN, True)]
    (conclusion,) = rig.guard.concluded
    assert (conclusion.ctx.tool, conclusion.envelope) == (EXPLAIN, answer)
    # The hypothetical sentence is not something a person said: it goes into no audit record.
    assert (conclusion.tainted, conclusion.text) == (None, None)


async def test_a_refused_operator_gets_no_explanation() -> None:
    rig = bench()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.SCOPE_MISSING)

    answer = await rig.explainer.explain(rig.ctx(EXPLAIN), lights_on(area="kitchen"))

    assert answer is rig.guard.refusal
    assert [conclusion.envelope for conclusion in rig.guard.concluded] == [answer]
    assert rig.policy.explained == []
    assert rig.view.taken == 0


class TracingExplainer:
    """A `PolicyExplainer` that opens a span, as the real engine does, to show what was bound."""

    def __init__(self, rig: Bench) -> None:
        self._rig = rig

    def explain(self, proposal: ProposedAction, snapshot: HouseSnapshot) -> PolicyExplanation:
        with self._rig.telemetry.span(SpanName.POLICY_EVALUATE):
            return self._rig.policy.explain(proposal, snapshot)


async def test_the_decision_id_is_bound_around_everything_an_explanation_causes() -> None:
    rig = bench()
    rig.policy.explanations.append(WOULD_RUN)
    tracing: PolicyExplainer = TracingExplainer(rig)
    explainer = ExplainService(
        rig.guard, rig.view, rig.clients, SimpleLookup(), rig.planner, tracing, rig.ids,
        rig.telemetry, rig.clock,
    )  # fmt: skip

    await explainer.explain(rig.ctx(EXPLAIN), lights_on(area="kitchen"))

    (span,) = rig.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (logged,) = rig.telemetry.events_named(LogEvent.OPERATOR_READ)
    assert span.context == logged.context == {"decision_id": asked_of(rig).decision_id}
    assert logged.fields == {"rows": 1, "redacted": 0}


class RecognisingPlanner:
    """An `UtterancePlanner` that really asks the house, so the link is shown to be reachable."""

    def __init__(self, rig: Bench) -> None:
        self._house = UncheckedHa(rig.link)

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        del client
        recognition = await self._house.recognise(text, language)
        entities = tuple(snapshot.entities[entity_id] for entity_id in recognition.candidates)
        if not recognition.matched or not entities:
            return FastPathMiss(ReasonCode.NOT_RECOGNISED)
        return FastPathPlan(recognition.intent or "", ActionKind.TURN_ON, entities)


async def test_whatever_is_explained_the_house_is_never_asked_to_do_anything() -> None:
    rig = bench()
    rig.house.script_sentence(
        "turn on the kitchen ceiling",
        Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,)),
    )
    explainer = ExplainService(
        rig.guard, rig.view, rig.clients, SimpleLookup(), RecognisingPlanner(rig), rig.policy,
        rig.ids, rig.telemetry, rig.clock,
    )  # fmt: skip
    rig.policy.explanations.extend([WOULD_RUN] * 3)
    questions = [
        ExplainRequest(KITCHEN, utterance="turn on the kitchen ceiling"),
        ExplainRequest(KITCHEN, utterance="open the pod bay doors"),
        lights_on(area="*"),
        lights_on(entity_ids=(Elm.front_door, Elm.garage_door)),
        ExplainRequest(ClientId("garden-node"), utterance="turn on the kitchen ceiling"),
    ]

    answers = [await explainer.explain(rig.ctx(EXPLAIN), question) for question in questions]

    assert [answer.status for answer in answers].count(EnvelopeStatus.OK) == 3
    assert any(isinstance(request, RecogniseSentence) for request in rig.link.asked)
    assert not any(isinstance(request, CallService) for request in rig.link.asked)
    assert rig.link.service_calls == ()
    assert rig.house.state_of(Elm.kitchen_ceiling) == rig.view.snapshot().state(Elm.kitchen_ceiling)
    assert rig.audit.records == []

"""`explain`: the decision described for an operator, with the TRUE reason, and never enacted."""

from __future__ import annotations

import dataclasses
import typing

from haso_house.domain import decisions
from haso_house.domain.actions import ActionKind
from haso_house.domain.approved import ApprovalMinter, ApprovalSeal, ApprovedAction
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.decisions import (
    DecisionOutcome,
    EntityVerdict,
    PolicyExplanation,
    ValueAdjustment,
    VerdictRule,
)
from haso_house.domain.ids import EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import clean_claims
from haso_house.testing.elm_cottage import Elm, elm_policy, kitchen_node, lounge_node
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    more_kitchen_lights,
    propose,
    routine,
    unattended,
)

K = ActionKind
HEATING, VOLUME = elm_policy().clamps
COOKING_SCENE = EntityId("scene.kitchen_cooking")


def test_an_approval_is_explained_with_its_tier_verdicts_and_the_services_that_would_run() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.hallway_ceiling, COOKING_SCENE)

    explanation = bench.engine.explain(propose(kitchen_node(), work), bench.snapshot)

    assert explanation == PolicyExplanation(
        outcome=DecisionOutcome.APPROVED,
        tier=Tier.KEY_ALONE,
        reason=None,
        confirmation=None,
        verdicts=(
            EntityVerdict(Elm.hallway_ceiling, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_SHARED),
            EntityVerdict(Elm.kitchen_ceiling, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_AREA),
            EntityVerdict(COOKING_SCENE, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_AREA),
        ),
        policy_serial=7,
        services=(HouseService.LIGHT_TURN_ON, HouseService.SCENE_TURN_ON),
    )


def test_a_clamped_value_is_explained_with_the_clamp_and_the_adjustment() -> None:
    bench = Bench.build()
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=28.0)

    explanation = bench.engine.explain(propose(lounge_node(), work), bench.snapshot)

    (verdict,) = explanation.verdicts
    assert (verdict.rule, verdict.clamp) == (VerdictRule.KEY_ALONE_AREA, HEATING)
    assert explanation.adjustment == ValueAdjustment("elm.heating", requested=28.0, applied=21.0)
    assert explanation.services == (HouseService.CLIMATE_SET_TEMPERATURE,)


def test_the_stated_maximum_is_explained_from_the_transcript_of_the_question() -> None:
    bench = Bench.build()
    work = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, value=55.0)
    said = clean_claims(transcript="volume to fifty five percent")

    explanation = bench.engine.explain(propose(kitchen_node(), work, claims=said), bench.snapshot)

    assert explanation.adjustment is None
    assert explanation.verdicts[0].clamp == VOLUME


def test_the_true_reason_is_shown_where_a_voice_client_would_be_told_no_match() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.server_rack, named=True)

    explanation = bench.engine.explain(propose(kitchen_node(), work), bench.snapshot)

    assert explanation.outcome is DecisionOutcome.REFUSED
    assert (explanation.reason, explanation.tier) == (ReasonCode.OUT_OF_SCOPE, None)
    assert explanation.verdicts == (
        EntityVerdict(Elm.kitchen_ceiling, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_AREA),
        EntityVerdict(Elm.server_rack, None, VerdictRule.OUT_OF_SCOPE),
    )
    assert (explanation.services, explanation.adjustment) == ((), None)


def test_a_never_refusal_names_the_rule_that_matched() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.front_door, Elm.door_release)

    explanation = bench.engine.explain(propose(kitchen_node(), work), bench.snapshot)

    assert (explanation.reason, explanation.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert [(v.rule, v.rule_id) for v in explanation.verdicts] == [
        (VerdictRule.NEVER_RULE, "elm.door_release"),
        (VerdictRule.NEVER_RULE, "builtin.lock"),
    ]
    assert explanation.services == ()


def test_too_many_targets_is_explained_without_a_verdict_per_target() -> None:
    spots = more_kitchen_lights(10)
    bench = Bench.build(extra=spots)
    work = bench.act(K.TURN_ON, *KITCHEN_LIGHTS, *(spot.entity_id for spot in spots))

    explanation = bench.engine.explain(propose(kitchen_node(), work), bench.snapshot)

    assert (explanation.reason, explanation.verdicts) == (ReasonCode.TOO_MANY_TARGETS, ())


def test_the_confirmation_that_would_be_asked_for_is_explained() -> None:
    bench = Bench.build()
    client = kitchen_node()
    wider = propose(client, bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.lounge_lamp))
    quiet = propose(client, bench.act(K.TURN_ON, Elm.kitchen_ceiling), claims=unattended())

    witness = bench.engine.explain(wider, bench.snapshot)
    soft = bench.engine.explain(quiet, bench.snapshot)

    assert witness.outcome is soft.outcome is DecisionOutcome.NEEDS_CONFIRMATION
    assert (witness.tier, witness.confirmation) == (Tier.WITNESS, ConfirmationKind.WITNESS)
    assert witness.reason is ReasonCode.WITNESS_REQUIRED
    assert (soft.tier, soft.confirmation) == (Tier.KEY_ALONE, ConfirmationKind.SOFT)
    assert soft.reason is ReasonCode.SOFT_CONFIRMATION_REQUIRED
    assert witness.services == soft.services == (HouseService.LIGHT_TURN_ON,)


def test_a_routine_is_explained_by_its_script() -> None:
    bench = Bench.build()
    snapshot = bench.snapshot

    alone = bench.engine.explain(propose(kitchen_node(), routine("goodnight")), snapshot)
    witnessed = bench.engine.explain(propose(kitchen_node(), routine("welcome_home")), snapshot)
    no_pin = bench.engine.explain(propose(lounge_node(), routine("welcome_home")), snapshot)
    unknown = bench.engine.explain(propose(kitchen_node(), routine("party")), snapshot)

    assert alone.verdicts == (
        EntityVerdict(Elm.goodnight, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_ROUTINE),
    )
    assert (alone.outcome, alone.services) == (
        DecisionOutcome.APPROVED,
        (HouseService.SCRIPT_TURN_ON,),
    )
    assert (witnessed.tier, witnessed.verdicts[0].rule) == (
        Tier.WITNESS,
        VerdictRule.WITNESS_SERVICE,
    )
    assert (no_pin.outcome, no_pin.reason) == (
        DecisionOutcome.REFUSED,
        ReasonCode.WITNESS_UNAVAILABLE,
    )
    assert (unknown.reason, unknown.verdicts) == (ReasonCode.UNKNOWN_ROUTINE, ())


def test_explaining_mints_nothing_and_emits_nothing() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.front_door)

    bench.engine.explain(propose(kitchen_node(), work), bench.snapshot)

    assert (bench.telemetry.events, bench.telemetry.spans, bench.telemetry.metrics) == ([], [], [])


def test_an_explanation_has_no_field_that_could_hold_an_approval() -> None:
    forbidden: set[object] = {ApprovedAction, ApprovalMinter, ApprovalSeal}
    seen: set[type] = set()

    def holds(annotation: object) -> bool:
        if annotation in forbidden:
            return True
        if dataclasses.is_dataclass(annotation) and isinstance(annotation, type):
            if annotation in seen:
                return False
            seen.add(annotation)
            hints = typing.get_type_hints(annotation)
            return any(holds(hint) for hint in hints.values())
        return any(holds(argument) for argument in typing.get_args(annotation))

    assert not holds(PolicyExplanation)
    assert holds(decisions.Approved), "the walk above does find an approval where there is one"

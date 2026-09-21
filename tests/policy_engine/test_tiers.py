"""Tiers are decided on RESOLVED entities: how many, where, which service, which label, what bound.

Each rule that raises a request to the WITNESS tier has a test here that approves on the key alone
once the rule is removed from the engine.
"""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.decisions import VerdictRule
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.policy_rules import PolicyDocument
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import make_entity, voice_client
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, Elm, kitchen_node, lounge_node
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    asked,
    more_kitchen_lights,
    propose,
    refused,
)

K = ActionKind
NO_CLAMPS = PolicyDocument(serial=1)
"""An empty policy file: no clamp, no routine, no audited scene."""

KITCHEN_BLIND = make_entity("cover.kitchen_blind", area="kitchen", device_class="blind")
KITCHEN_VACUUM = make_entity("vacuum.kitchen", area="kitchen")
KITCHEN_THERMOSTAT = make_entity("climate.kitchen_thermostat", area="kitchen")
KITCHEN_SAFE_LIGHT = make_entity("light.kitchen_safe", area="kitchen", labels=["haso_witness"])
STUDY_LABELLED = make_entity("light.study_cabinet", area="study", labels=["haso_witness"])
FURNITURE = (KITCHEN_BLIND, KITCHEN_VACUUM, KITCHEN_THERMOSTAT, KITCHEN_SAFE_LIGHT, STUDY_LABELLED)


def test_six_kitchen_entities_run_on_the_key_alone() -> None:
    spots = more_kitchen_lights(3)
    bench = Bench.build(extra=spots)
    six = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in spots))

    decision = approved(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, *six))))

    assert decision.action.tier is Tier.KEY_ALONE
    assert decision.action.entity_ids == tuple(sorted(six))
    assert decision.action.proof is None
    assert bench.seal.covers(decision.action)


@pytest.mark.parametrize("count", [7, 12])
def test_seven_to_twelve_entities_need_a_witness_and_none_is_trimmed(count: int) -> None:
    spots = more_kitchen_lights(count - len(KITCHEN_LIGHTS))
    bench = Bench.build(extra=spots)
    targets = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in spots))

    decision = asked(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, *targets))))

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert decision.entity_ids == tuple(sorted(targets))
    assert decision.prompt == "Press the confirm button and I'll do it."


def test_the_same_target_listed_twice_is_one_target() -> None:
    bench = Bench.build()
    doubled = (*KITCHEN_LIGHTS, *KITCHEN_LIGHTS, Elm.kitchen_ceiling)

    decision = approved(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, *doubled))))

    (call,) = decision.action.calls
    assert call.entity_ids == tuple(sorted(KITCHEN_LIGHTS))


def test_the_clients_own_room_and_its_shared_set_run_on_the_key_alone() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_OFF, Elm.kitchen_ceiling, Elm.hallway_ceiling)

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    (call,) = decision.action.calls
    assert call.service is HouseService.LIGHT_TURN_OFF
    assert call.entity_ids == (Elm.hallway_ceiling, Elm.kitchen_ceiling)


@pytest.mark.parametrize(
    ("entity", "kind", "value", "rule"),
    [
        (KITCHEN_BLIND, K.OPEN, None, VerdictRule.WITNESS_SERVICE),
        (KITCHEN_BLIND, K.SET_POSITION, 50.0, VerdictRule.WITNESS_SERVICE),
        (KITCHEN_VACUUM, K.START, None, VerdictRule.WITNESS_SERVICE),
        (KITCHEN_THERMOSTAT, K.SET_HVAC_MODE, "heat", VerdictRule.WITNESS_SERVICE),
        (KITCHEN_SAFE_LIGHT, K.TURN_ON, None, VerdictRule.WITNESS_LABEL),
    ],
)
def test_some_things_need_a_witness_even_alone_in_the_clients_own_room(
    entity: Entity, kind: ActionKind, value: float | str | None, rule: VerdictRule
) -> None:
    bench = Bench.build(extra=FURNITURE)
    proposal = propose(kitchen_node(), bench.act(kind, entity.entity_id, value=value))

    decision = asked(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert (verdict.tier, verdict.rule) == (Tier.WITNESS, rule)


def test_another_area_inside_the_witness_scope_needs_a_witness() -> None:
    bench = Bench.build(extra=FURNITURE)
    client = kitchen_node()
    by_area = propose(client, bench.act(K.TURN_ON, Elm.lounge_lamp))
    by_label = propose(client, bench.act(K.TURN_ON, STUDY_LABELLED.entity_id))

    for proposal in (by_area, by_label):
        (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts
        assert asked(bench.evaluate(proposal)).kind is ConfirmationKind.WITNESS
        assert (verdict.tier, verdict.rule) == (Tier.WITNESS, VerdictRule.WITNESS_SCOPE)


def test_one_witness_target_raises_the_whole_request() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.lounge_lamp)

    decision = asked(bench.evaluate(propose(kitchen_node(), work)))

    assert decision.tier is Tier.WITNESS
    assert decision.entity_ids == (Elm.kitchen_ceiling, Elm.lounge_lamp)


@pytest.mark.parametrize(
    ("entity_id", "kind", "value"),
    [
        (KITCHEN_THERMOSTAT.entity_id, K.SET_TEMPERATURE, 35.0),
        (Elm.kitchen_speaker, K.SET_VOLUME, 100.0),
    ],
)
def test_a_volume_or_set_point_with_no_clamp_needs_a_witness(
    entity_id: str, kind: ActionKind, value: float
) -> None:
    # NO CLAMP, NO KEY-ALONE: with an empty policy file a stolen key cannot set 35 degrees.
    bench = Bench.build(NO_CLAMPS, extra=FURNITURE)
    proposal = propose(kitchen_node(), bench.act(kind, entity_id, value=value))

    decision = asked(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert (verdict.rule, verdict.clamp) == (VerdictRule.NO_CLAMP, None)


def test_a_key_with_no_witness_cannot_set_35_degrees_under_an_empty_policy() -> None:
    bench = Bench.build(NO_CLAMPS)
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=35.0)

    decision = refused(bench.evaluate(propose(lounge_node(), work)))

    assert (decision.reason, decision.tier) == (ReasonCode.WITNESS_UNAVAILABLE, Tier.WITNESS)


def test_a_client_without_a_witness_pin_cannot_reach_the_witness_tier() -> None:
    bench = Bench.build()
    work = bench.act(K.OPEN, Elm.lounge_blind)

    decision = refused(bench.evaluate(propose(lounge_node(), work)))

    assert (decision.reason, decision.tier) == (ReasonCode.WITNESS_UNAVAILABLE, Tier.WITNESS)
    assert decision.blocked == ()


def test_a_pin_that_resolves_to_no_entity_is_no_witness() -> None:
    bench = Bench.build()
    missing = EntityRef("binary_sensor", "esphome", "elm-never-fitted")
    client = voice_client("kitchen-node", witness_areas=["lounge"], witness_pin=missing)

    decision = refused(bench.evaluate(propose(client, bench.act(K.TURN_ON, Elm.lounge_lamp))))

    assert decision.reason is ReasonCode.WITNESS_UNAVAILABLE


def test_a_pin_that_resolves_to_two_entities_is_no_witness() -> None:
    twin = make_entity(
        "binary_sensor.kitchen_confirm_twin",
        area="kitchen",
        platform=KITCHEN_BUTTON.platform,
        unique_id=KITCHEN_BUTTON.unique_id,
    )
    bench = Bench.build(extra=[twin])

    decision = refused(
        bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, Elm.lounge_lamp)))
    )

    assert decision.reason is ReasonCode.WITNESS_UNAVAILABLE


def test_a_missing_pin_does_not_matter_for_what_the_key_alone_may_do() -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(propose(lounge_node(), bench.act(K.TURN_ON, Elm.lounge_lamp)))
    )

    assert decision.action.tier is Tier.KEY_ALONE

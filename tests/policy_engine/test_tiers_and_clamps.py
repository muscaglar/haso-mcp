"""What runs on the key alone, what needs a witness, and how a number is brought inside a clamp."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    Approved,
    Client,
    ConfirmationKind,
    DecisionOutcome,
    Entity,
    EntityRef,
    EntryPoint,
    HouseService,
    KeyAloneScope,
    LabelId,
    NumericClamp,
    PolicyDocument,
    ProposedAction,
    ReasonCode,
    Refused,
    Tier,
    ValueAdjustment,
    VerdictRule,
    WitnessScope,
    outcome_of,
)
from haso_house.ports import LogEvent
from haso_house.testing import (
    KITCHEN_BUTTON,
    KITCHEN_SPEAKER,
    Elm,
    clean_claims,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
    voice_client,
)
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    asked,
    more_kitchen_lights,
    propose,
    refused,
    unattended,
)

# ------------------------------------------------------------------------------------------------
# Tiers are decided on RESOLVED entities: how many, where, which service, which label, what bound.
#
# Each rule that raises a request to the WITNESS tier has a test here that approves on the key alone
# once the rule is removed from the engine.
# ------------------------------------------------------------------------------------------------

K = ActionKind
NO_CLAMPS = PolicyDocument(serial=1)
"""An empty policy file: no clamp, no routine, no audited scene."""

KITCHEN_BLIND = make_entity("cover.kitchen_blind", area="kitchen", device_class="blind")
KITCHEN_VACUUM = make_entity("vacuum.kitchen", area="kitchen")
KITCHEN_THERMOSTAT = make_entity("climate.kitchen_thermostat", area="kitchen")
KITCHEN_SAFE_LIGHT = make_entity("light.kitchen_safe", area="kitchen", labels=["haso_witness"])
STUDY_LABELLED = make_entity("light.study_cabinet", area="study", labels=["haso_witness"])
LABELLED_NOWHERE = make_entity("light.meter_cupboard", labels=["haso_witness"])
"""In no area at all: the kitchen node reaches it through its witness label only."""
FURNITURE = (
    KITCHEN_BLIND,
    KITCHEN_VACUUM,
    KITCHEN_THERMOSTAT,
    KITCHEN_SAFE_LIGHT,
    STUDY_LABELLED,
    LABELLED_NOWHERE,
)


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
    assert decision.prompt == f"Press the confirm button to turn on {count} things in the Kitchen."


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
    ("kind", "targets", "approves"),
    [
        (K.OPEN, (Elm.lounge_blind,), "open 1 thing in the Lounge"),
        (K.TURN_ON, (Elm.kitchen_ceiling, Elm.lounge_lamp), "turn on 2 things in 2 rooms"),
        (K.TURN_ON, (LABELLED_NOWHERE.entity_id,), "turn on 1 thing"),
        # A room is named only when EVERY target is in it.
        (K.TURN_ON, (Elm.kitchen_ceiling, LABELLED_NOWHERE.entity_id), "turn on 2 things"),
    ],
)
def test_a_witness_prompt_says_what_the_press_will_approve_and_names_no_entity(
    kind: ActionKind, targets: tuple[str, ...], approves: str
) -> None:
    # The node speaks the prompt verbatim: it is the person's one chance to refuse a wrong request.
    bench = Bench.build(extra=FURNITURE)

    decision = asked(bench.evaluate(propose(kitchen_node(), bench.act(kind, *targets))))

    assert decision.prompt == f"Press the confirm button to {approves}."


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


@pytest.mark.parametrize(
    ("document", "kind", "value"),
    [
        pytest.param(None, K.OPEN, None, id="the blind of its own room"),
        pytest.param(NO_CLAMPS, K.SET_TEMPERATURE, 35.0, id="35 degrees under an empty policy"),
    ],
)
def test_a_client_without_a_witness_pin_cannot_reach_the_witness_tier(
    document: PolicyDocument | None, kind: ActionKind, value: float | None
) -> None:
    bench = Bench.build(document)
    target = Elm.lounge_blind if kind is K.OPEN else Elm.lounge_thermostat

    decision = refused(bench.evaluate(propose(lounge_node(), bench.act(kind, target, value=value))))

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


# ------------------------------------------------------------------------------------------------
# Clamps: a number is brought inside the owner's bounds before it becomes service data.
#
# The higher `stated_maximum` applies only when the SERVER finds the number in the turn transcript.
# ------------------------------------------------------------------------------------------------


def heating(
    bench: Bench, value: float | str | None, transcript: str = "", unit: str | None = None
) -> ProposedAction:
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=value, unit=unit)
    return propose(lounge_node(), work, claims=clean_claims(transcript=transcript))


def test_28_degrees_is_approved_as_21_and_the_change_is_reported() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(heating(bench, 28.0, "make it really warm in here")))

    (call,) = decision.action.calls
    assert call.service is HouseService.CLIMATE_SET_TEMPERATURE
    assert dict(call.data) == {"temperature": 21.0}
    assert decision.adjustment == ValueAdjustment("elm.heating", requested=28.0, applied=21.0)
    assert decision.action.tier is Tier.KEY_ALONE
    (clamped,) = bench.telemetry.events_named(LogEvent.POLICY_CLAMPED)
    assert clamped.fields == {"clamp_id": "elm.heating"}


@pytest.mark.parametrize("tool", [EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE])
def test_23_degrees_is_approved_only_when_the_server_finds_it_in_the_transcript(
    tool: EntryPoint,
) -> None:
    # Through the fast path the transcript IS the request, and it is read in the same way.
    bench = Bench.build()
    stated = replace(heating(bench, 23.0, "set the heating to twenty three"), tool=tool)
    unstated = replace(heating(bench, 23.0, "set the heating to cosy"), tool=tool)

    said = approved(bench.evaluate(stated))
    not_said = approved(bench.evaluate(unstated))

    assert said.action.tool is tool
    assert dict(said.action.calls[0].data) == {"temperature": 23.0}
    assert said.adjustment is None
    assert dict(not_said.action.calls[0].data) == {"temperature": 21.0}
    assert not_said.adjustment == ValueAdjustment("elm.heating", requested=23.0, applied=21.0)
    # One event for the one approval whose value a clamp changed.
    assert len(bench.telemetry.events_named(LogEvent.POLICY_CLAMPED)) == 1


def test_a_value_inside_the_bounds_is_sent_as_asked_and_nothing_is_reported() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(heating(bench, 19.5)))

    assert dict(decision.action.calls[0].data) == {"temperature": 19.5}
    assert decision.adjustment is None
    assert bench.telemetry.events_named(LogEvent.POLICY_CLAMPED) == []


def test_a_volume_is_clamped_in_percent_and_sent_as_a_fraction() -> None:
    bench = Bench.build()
    work = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, value=150.0, unit="%")

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    assert dict(decision.action.calls[0].data) == {"volume_level": 0.4}
    assert decision.adjustment == ValueAdjustment("elm.volume", requested=150.0, applied=40.0)


@pytest.mark.parametrize("value", ["28", None, True, float("nan"), float("inf"), 10**400])
def test_a_value_that_is_no_finite_number_is_refused_and_never_repaired(
    value: float | str | None,
) -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(heating(bench, value)))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION
    assert bench.telemetry.events_named(LogEvent.POLICY_CLAMPED) == []


def test_a_set_point_in_a_unit_that_is_no_temperature_is_refused() -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(heating(bench, 20.0, unit="%")))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_clamp_is_not_reported_for_a_question_or_a_refusal() -> None:
    bench = Bench.build()
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=28.0)
    no_wake_word = propose(lounge_node(), work, claims=unattended())
    tainted = propose(lounge_node(), work, session_tainted=True)

    asked(bench.evaluate(no_wake_word))
    refused(bench.evaluate(tainted))

    assert bench.telemetry.events_named(LogEvent.POLICY_CLAMPED) == []


def test_a_clamp_pinned_to_one_entity_wins_and_each_target_gets_its_own_call() -> None:
    nursery = make_entity("media_player.kitchen_radio", area="kitchen")
    quiet = NumericClamp("elm.radio", K.SET_VOLUME, 0.0, 20.0, entity=nursery.ref)
    document = replace(elm_policy(), clamps=(*elm_policy().clamps, quiet))
    bench = Bench.build(document, extra=[nursery])
    work = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, nursery.entity_id, value=90.0)

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    sent = {call.entity_ids: dict(call.data) for call in decision.action.calls}
    assert sent == {
        (nursery.entity_id,): {"volume_level": 0.2},
        (Elm.kitchen_speaker,): {"volume_level": 0.4},
    }
    # The first target, in entity id order, whose value a clamp changed.
    assert decision.adjustment == ValueAdjustment("elm.radio", requested=90.0, applied=20.0)


# ------------------------------------------------------------------------------------------------
# A scope of ALL areas, narrowed by domain: it only widens WHERE; every other rule stays on top.
# ------------------------------------------------------------------------------------------------

ONLY_LIGHTS = frozenset({"light"})
WALL_PANEL = replace(
    voice_client("wall-panel", area="hallway", witness_pin=KITCHEN_BUTTON),
    key_alone=KeyAloneScope(
        shared=frozenset({KITCHEN_SPEAKER}), all_areas=True, domains=ONLY_LIGHTS
    ),
    witness_scope=WitnessScope(labels=frozenset({LabelId("haso_witness")}), domains=ONLY_LIGHTS),
)
"""Every light of the house on the key alone, one pinned speaker, and whatever is labelled."""
EVERYWHERE = replace(WALL_PANEL, key_alone=KeyAloneScope(all_areas=True))
UNBOUNDED = replace(elm_policy(), clamps=())
"""Elm's policy, door-release pin included, with no clamp at all."""
WIDE_FURNITURE = (
    make_entity("light.loft_spare", platform="hue"),  # nobody gave it an area
    make_entity("light.attic_ceiling", area="attic", platform="hue"),  # the house has no attic
    make_entity("light.server_rack_strip", area="study", labels=["critical_power"]),
    make_entity("cover.meter_hatch", device_class="blind", labels=["haso_witness"]),
)
ALL_13_LIGHTS = (
    *("light.bedroom_ceiling", "light.bedroom_lamp", "light.bedroom_wardrobe"),
    *("light.hallway_ceiling", "light.hallway_porch"),
    *("light.kitchen_ceiling", "light.kitchen_counter", "light.kitchen_table"),
    *("light.lounge_ceiling", "light.lounge_lamp", "light.lounge_shelf"),
    *("light.study_ceiling", "light.study_desk"),
)
"""Written out: the ordinary lights of Elm Cottage, which span all five rooms."""

_ALONE = (DecisionOutcome.APPROVED, Tier.KEY_ALONE)
_WITNESS = (DecisionOutcome.NEEDS_CONFIRMATION, Tier.WITNESS)
_HIDDEN = (DecisionOutcome.REFUSED, ReasonCode.OUT_OF_SCOPE)
_NEVER = (DecisionOutcome.REFUSED, ReasonCode.NEVER_TIER)
_TOO_MANY = (DecisionOutcome.REFUSED, ReasonCode.TOO_MANY_TARGETS)
ALL_AREAS_CASES: dict[str, tuple[Client, ActionKind, tuple[str, ...], tuple[object, object]]] = {
    "a light in any room": (WALL_PANEL, K.TURN_ON, ("light.bedroom_lamp",), _ALONE),
    "a light with no area": (WALL_PANEL, K.TURN_ON, ("light.loft_spare",), _HIDDEN),
    "a light of an area the house lacks": (
        WALL_PANEL,
        K.TURN_ON,
        ("light.attic_ceiling",),
        _HIDDEN,
    ),
    "another domain": (WALL_PANEL, K.MEDIA_PAUSE, ("media_player.lounge_tv",), _HIDDEN),
    "a shared pin outside the domains": (WALL_PANEL, K.MEDIA_PAUSE, (Elm.kitchen_speaker,), _ALONE),
    "a witness label outside the domains": (WALL_PANEL, K.OPEN, ("cover.meter_hatch",), _WITNESS),
    "a light the owner pinned NEVER": (WALL_PANEL, K.TURN_ON, (Elm.door_release,), _NEVER),
    "a critical_power light": (WALL_PANEL, K.TURN_ON, ("light.server_rack_strip",), _NEVER),
    "a lock, with no domains at all": (EVERYWHERE, K.TURN_ON, (Elm.front_door,), _NEVER),
    "a set-point no clamp bounds": (
        EVERYWHERE,
        K.SET_TEMPERATURE,
        (Elm.lounge_thermostat,),
        _WITNESS,
    ),
    "six lights across the house": (WALL_PANEL, K.TURN_OFF, ALL_13_LIGHTS[:6], _ALONE),
    "seven lights across the house": (WALL_PANEL, K.TURN_OFF, ALL_13_LIGHTS[:7], _WITNESS),
    "thirteen lights": (WALL_PANEL, K.TURN_OFF, ALL_13_LIGHTS, _TOO_MANY),
}


@pytest.mark.parametrize("case", ALL_AREAS_CASES)
def test_all_areas_widens_where_a_key_reaches_and_no_other_rule(case: str) -> None:
    client, kind, targets, expected = ALL_AREAS_CASES[case]
    bench = Bench.build(UNBOUNDED, extra=WIDE_FURNITURE)
    value = 35.0 if kind is K.SET_TEMPERATURE else None

    decision = bench.evaluate(propose(client, bench.act(kind, *targets, value=value, named=True)))

    if isinstance(decision, Refused):
        found: object = decision.reason
    else:
        found = decision.action.tier if isinstance(decision, Approved) else decision.tier
    assert (outcome_of(decision), found) == expected

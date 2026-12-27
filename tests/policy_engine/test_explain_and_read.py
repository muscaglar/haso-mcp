"""The side of the engine that decides nothing: `explain`, `readable` and the reach list."""

from __future__ import annotations

import dataclasses
import typing
from dataclasses import replace

import pytest

from haso_house.domain import (
    PRIVATE_LABEL,
    ActionKind,
    ApprovalMinter,
    ApprovalSeal,
    Approved,
    ApprovedAction,
    AreaId,
    Client,
    ConfirmationKind,
    DecisionOutcome,
    Entity,
    EntityAction,
    EntityId,
    EntityVerdict,
    HouseService,
    LabelId,
    LightLook,
    PolicyExplanation,
    ReasonCode,
    Tier,
    ValueAdjustment,
    VerdictRule,
)
from haso_house.policy import ANY_COLOR, KeyAloneReach
from haso_house.testing import (
    Elm,
    SequentialIdSource,
    clean_claims,
    elm_clients,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
    operator_client,
    voice_client,
)
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    light_group,
    more_kitchen_lights,
    propose,
    refused,
    routine,
    unattended,
)

# ------------------------------------------------------------------------------------------------
# `explain`: the decision described for an operator, with the TRUE reason, and never enacted.
# ------------------------------------------------------------------------------------------------

K = ActionKind
HEATING, VOLUME, WHITE = elm_policy().clamps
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
    assert holds(Approved), "the walk above does find an approval where there is one"


# ------------------------------------------------------------------------------------------------
# `readable`: the read scope. Deny by default, and never a NEVER entity.
# ------------------------------------------------------------------------------------------------


def readable_ids(bench: Bench, *, by: str) -> list[EntityId]:
    clients = {"kitchen": kitchen_node(), "lounge": lounge_node()}
    everything = sorted(bench.snapshot.entities.values(), key=lambda entity: entity.entity_id)
    readable = bench.engine.readable(clients[by], everything, bench.snapshot)
    return [entity.entity_id for entity in readable]


def test_a_client_reads_its_own_room_its_shared_set_and_its_witness_scope() -> None:
    ids = readable_ids(Bench.build(), by="kitchen")

    assert Elm.kitchen_ceiling in ids  # its own room
    assert Elm.kitchen_temperature in ids  # a sensor is readable although nothing can act on it
    assert Elm.hallway_ceiling in ids  # the shared set
    assert Elm.lounge_thermostat in ids  # the witness scope
    assert ids == sorted(ids), "the order of the entities handed in is kept"


def test_everything_else_is_denied_by_default() -> None:
    ids = readable_ids(Bench.build(), by="kitchen")

    assert "light.bedroom_lamp" not in ids  # another room
    assert "sensor.outdoor_temperature" not in ids  # no area at all
    assert Elm.goodnight not in ids
    assert readable_ids(Bench.build(), by="lounge") == [
        "binary_sensor.lounge_confirm_button",
        "climate.lounge_thermostat",
        "cover.lounge_blind",
        "light.lounge_ceiling",
        "light.lounge_lamp",
        "light.lounge_shelf",
        "media_player.lounge_speaker",
        "media_player.lounge_tv",
        "scene.lounge_movie",
        "sensor.lounge_lamp_power",  # the lamp's firmware `update` beside it is NEVER: not here
    ]


def test_a_never_entity_is_not_readable_even_inside_the_clients_scope() -> None:
    # The hallway is in the kitchen node's witness scope; the lock, the alarm panel, the siren,
    # the doorbell button and the door release all live there.
    bench = Bench.build()
    ids = readable_ids(bench, by="kitchen")
    hallway = [entity.entity_id for entity in bench.snapshot.entities_in(AreaId("hallway"))]

    assert sorted(set(hallway) & set(ids)) == [
        Elm.hallway_ceiling,
        "light.hallway_porch",
        "vacuum.downstairs",
    ]
    assert Elm.front_door not in ids
    assert Elm.door_release not in ids


def test_a_setting_that_a_device_brought_into_a_room_is_read_only_where_it_is_named() -> None:
    # Home Assistant asks for an area whenever a device is new. One tap, and every setting of a
    # panel or a phone, a line somebody asked it to remember included, stands in that room.
    line = make_entity("text.panel_memory_1", area="kitchen", entity_category="config")
    battery = make_entity("sensor.panel_battery", area="kitchen", entity_category="diagnostic")
    bench, both = Bench.build(extra=[line, battery]), (line, battery)
    node, labelled = kitchen_node(), replace(line, labels=frozenset({LabelId("haso_witness")}))
    pinned = replace(node, key_alone=replace(node.key_alone, shared=frozenset({line.ref})))

    assert bench.engine.readable(node, both, bench.snapshot) == (battery,)
    assert bench.engine.readable(pinned, both, bench.snapshot) == both
    assert bench.engine.readable(node, [labelled], bench.snapshot) == (labelled,)


SAID = make_entity("sensor.last_heard", area="kitchen", platform="mqtt", labels=(PRIVATE_LABEL,))
ADDRESS = make_entity("sensor.ana_phone_address", area="kitchen", platform="mobile_app")
WHEREABOUTS = make_entity("sensor.ana_phone_area", area="kitchen", platform="bermuda")


@pytest.mark.parametrize("private", [SAID, ADDRESS, WHEREABOUTS], ids=lambda e: e.ref.platform)
def test_what_tells_of_a_person_is_read_only_where_the_entry_names_it(private: Entity) -> None:
    # It stands in the kitchen, as a phone does that lies there: the last sentence somebody said,
    # a street address, the room a phone is in. The room is no reason to read any of it aloud.
    bench, node = Bench.build(extra=[private]), kitchen_node()
    pinned = replace(node, key_alone=replace(node.key_alone, shared=frozenset({private.ref})))
    labels = frozenset({*node.witness_scope.labels, PRIVATE_LABEL})
    listing = replace(node, witness_scope=replace(node.witness_scope, labels=labels))

    assert bench.engine.readable(node, [private], bench.snapshot) == ()
    assert bench.engine.readable(listing, [private], bench.snapshot) == ()
    assert bench.engine.readable(pinned, [private], bench.snapshot) == (private,)


def test_a_private_label_changes_nothing_of_who_may_act() -> None:
    lamp = make_entity("light.kitchen_reading_lamp", area="kitchen", labels=(PRIVATE_LABEL,))
    bench = Bench.build(extra=[lamp])

    decision = bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, lamp.entity_id)))

    assert approved(decision).action.entity_ids == (lamp.entity_id,)


def test_a_client_with_no_reach_reads_nothing() -> None:
    bench = Bench.build()
    everything = list(bench.snapshot.entities.values())
    homeless = voice_client("spare-node", area="attic")

    for client in (operator_client(), homeless):
        assert bench.engine.readable(client, everything, bench.snapshot) == ()


def test_reading_emits_no_telemetry() -> None:
    bench = Bench.build()

    bench.engine.readable(kitchen_node(), list(bench.snapshot.entities.values()), bench.snapshot)

    assert (bench.telemetry.events, bench.telemetry.spans, bench.telemetry.metrics) == ([], [], [])


# ------------------------------------------------------------------------------------------------
# What a stolen key can do: every (entity, service) the engine APPROVES with no confirmation.
#
# The reviewable reach list is generated elsewhere, from `explain`. This asks `evaluate` itself, by
# brute force over every entity of Elm Cottage and every action kind, as a clean and attended turn,
# and pins the answer. Anything that widens it has to change this test, in plain sight.
# ------------------------------------------------------------------------------------------------

PROBE_VALUES: dict[ActionKind, float | str] = {
    K.SET_BRIGHTNESS: 50.0,
    K.SET_TEMPERATURE: 20.0,
    K.SET_HVAC_MODE: "heat",
    K.SET_VOLUME: 20.0,
    K.SET_POSITION: 50.0,
}
LIGHT = {"light.turn_on", "light.turn_off"}
MEDIA = {
    "media_player.media_play",
    "media_player.media_pause",
    "media_player.media_stop",
    "media_player.media_next_track",
    "media_player.media_previous_track",
    "media_player.volume_set",
    "media_player.volume_mute",
}
MEDIA_THAT_CANNOT_MUTE = MEDIA - {"media_player.volume_mute"}
"""A player that takes a volume and cannot mute: a mute of it is a volume of 0."""


def reach_of(client: Client, bench: Bench) -> dict[str, set[str]]:
    """Every service each entity gets from `client`'s key alone, asked one entity at a time."""
    reach: dict[str, set[str]] = {}
    for entity in bench.snapshot.entities.values():
        for asked, look in ((kind, look) for kind in ActionKind for look in _looks(kind)):
            work = EntityAction(asked, (entity,), PROBE_VALUES.get(asked), look=look)
            decision = bench.evaluate(propose(client, work))
            if isinstance(decision, Approved):
                for call in decision.action.calls:  # a group is called as its members
                    for called in call.entity_ids:
                        reach.setdefault(called, set()).add(call.service.dotted)
    for routine_id in ("goodnight", "welcome_home", "fountain_off"):
        decision = bench.evaluate(propose(client, routine(routine_id)))
        if isinstance(decision, Approved):
            (call,) = decision.action.calls
            reach.setdefault(call.entity_ids[0], set()).add(call.service.dotted)
    return reach


def _looks(kind: ActionKind) -> tuple[LightLook | None, ...]:
    """A white and a colour for `set_light`, asked one at a time; no look for any other kind."""
    if kind is K.SET_LIGHT:
        return (LightLook(color_temp=3000.0), LightLook(color=(255, 0, 0)))
    return (None,)


def test_the_reach_of_the_kitchen_nodes_key_is_its_room_the_shared_light_and_two_routines() -> None:
    assert reach_of(kitchen_node(), Bench.build()) == {
        "light.kitchen_ceiling": LIGHT,
        "light.kitchen_counter": LIGHT,
        "light.kitchen_table": LIGHT,
        "light.hallway_ceiling": LIGHT,
        "scene.kitchen_cooking": {"scene.turn_on"},
        "media_player.kitchen_speaker": MEDIA,
        "script.goodnight": {"script.turn_on"},
        "script.fountain_off": {"script.turn_on"},
    }


def test_the_reach_of_the_lounge_nodes_key_stops_at_the_blind_and_at_the_heating_mode() -> None:
    assert reach_of(lounge_node(), Bench.build()) == {
        "light.lounge_ceiling": LIGHT,
        "light.lounge_lamp": LIGHT,
        "light.lounge_shelf": LIGHT,
        "scene.lounge_movie": {"scene.turn_on"},
        "media_player.lounge_speaker": MEDIA_THAT_CANNOT_MUTE,
        "media_player.lounge_tv": MEDIA,
        "climate.lounge_thermostat": {"climate.set_temperature"},
        "script.goodnight": {"script.turn_on"},
        "script.fountain_off": {"script.turn_on"},
    }


def test_the_generated_reach_list_is_line_for_line_what_evaluate_approves_alone() -> None:
    # `haso-mcp reach` is the owner's review of what a stolen key can do. It is generated from
    # `explain`; what runs is decided by `evaluate`. On a house with a group and a lamp the owner
    # labelled for a witness, the two must tell the same story, for every client of Elm Cottage.
    safe = make_entity(
        "light.kitchen_safe", area="kitchen", platform="hue", labels=["haso_witness"]
    )
    pair = light_group("kitchen_pair", Elm.kitchen_ceiling, "light.kitchen_counter")
    bench = Bench.build(extra=[safe], groups=[pair])
    clients = {entry.client.client_id: entry.client for entry in elm_clients().entries}

    entries = KeyAloneReach(bench.engine, SequentialIdSource()).generate(
        tuple(clients.values()), elm_policy(), bench.snapshot
    )

    listed: dict[str, dict[str, set[str]]] = {}
    for entry in entries:
        services = listed.setdefault(entry.client_id, {}).setdefault(entry.entity_id, set())
        services.add(entry.service.dotted)
    assert listed == {
        "kitchen-node": reach_of(kitchen_node(), bench),
        "lounge-node": reach_of(lounge_node(), bench),
    }
    # The group has no line of its own (its members have theirs), and the labelled lamp has none.
    assert not {"light.kitchen_pair", safe.entity_id} & set(listed["kitchen-node"])
    for entry in entries:
        if entry.bounds is not None:  # the bounds printed are the ones `evaluate` applies
            client = clients[entry.client_id]
            if entry.routine is not None:  # a routine that takes a length: both ends of it run
                (low, high) = (int(each) for each in entry.bounds.removesuffix(" min").split(".."))
                for minutes in (low, high):
                    run = replace(routine(entry.routine), minutes=minutes)
                    (call,) = approved(bench.evaluate(propose(client, run))).action.calls
                    assert call.data == {"minutes": minutes}
                for minutes in (low - 1, high + 1):
                    run = replace(routine(entry.routine), minutes=minutes)
                    refused(bench.evaluate(propose(client, run)))
                continue
            if entry.bounds == ANY_COLOR:
                red = bench.light(entry.entity_id, look=LightLook(color=(255, 0, 0)))
                (call,) = approved(bench.evaluate(propose(client, red))).action.calls
                assert call.data == {"rgb_color": (255, 0, 0)}
                continue
            if entry.service is HouseService.LIGHT_TURN_ON:
                work = bench.light(entry.entity_id, look=LightLook(color_temp=99999.0))
            elif entry.service is HouseService.MEDIA_VOLUME_SET:
                work = bench.act(K.SET_VOLUME, entry.entity_id, value=99.0)
            else:
                work = bench.act(K.SET_TEMPERATURE, entry.entity_id, value=99.0)
            adjustment = approved(bench.evaluate(propose(client, work))).adjustment
            assert adjustment is not None
            assert f"..{adjustment.applied:g}" in entry.bounds

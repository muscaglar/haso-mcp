"""The pure rules under the engine: the tier by entity count, the clamps and the policy hash."""

from __future__ import annotations

import inspect
import math
import re
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    KEY_ALONE_MAX_ENTITIES,
    WITNESS_MAX_ENTITIES,
    ActionKind,
    AreaId,
    Client,
    ClientId,
    ClientKind,
    ClientLimits,
    Entity,
    EntityId,
    EntityRef,
    HouseService,
    KeyAloneScope,
    LabelId,
    NumericClamp,
    Scope,
    ServiceCall,
    Tier,
    ValueAdjustment,
    WitnessScope,
)
from haso_house.policy.rules import (
    apply_clamp,
    clamp_for,
    policy_hash,
    stated_by_user,
    tier_for_count,
)
from haso_house.service_table import plan_service
from haso_house.testing import HALLWAY_CEILING, LOUNGE_BUTTON, elm_policy, kitchen_node, make_entity

# ------------------------------------------------------------------------------------------------
# The number of resolved entities alone places a call in a tier, or in none.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "tier"),
    [
        (-1, None),
        (0, None),
        (1, Tier.KEY_ALONE),
        (6, Tier.KEY_ALONE),
        (7, Tier.WITNESS),
        (12, Tier.WITNESS),
        (13, None),
        (10_000, None),
    ],
)
def test_the_entity_count_alone_places_a_call_in_a_tier_or_in_none(
    count: int, tier: Tier | None
) -> None:
    assert tier_for_count(count) is tier


def test_the_boundaries_are_the_domains_limits_and_not_a_copy_of_them() -> None:
    assert tier_for_count(KEY_ALONE_MAX_ENTITIES) is Tier.KEY_ALONE
    assert tier_for_count(KEY_ALONE_MAX_ENTITIES + 1) is Tier.WITNESS
    assert tier_for_count(WITNESS_MAX_ENTITIES) is Tier.WITNESS
    assert tier_for_count(WITNESS_MAX_ENTITIES + 1) is None


# ------------------------------------------------------------------------------------------------
# Clamps bring a requested number inside the owner's bounds; only spoken numbers reach higher.
# ------------------------------------------------------------------------------------------------

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=400)

ELM_CLAMPS = elm_policy().clamps
HEATING, VOLUME = ELM_CLAMPS
LOUNGE_THERMOSTAT = make_entity("climate.lounge_thermostat", area="lounge")
BEDROOM_THERMOSTAT = make_entity("climate.bedroom_thermostat", area="bedroom")
KITCHEN_SPEAKER = make_entity("media_player.kitchen_speaker", area="kitchen")
BEDROOM_ONLY = NumericClamp(
    "elm.bedroom_heating", ActionKind.SET_TEMPERATURE, 15.0, 19.0, entity=BEDROOM_THERMOSTAT.ref
)


def test_a_general_clamp_applies_to_every_target_of_its_action() -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, ELM_CLAMPS) is HEATING
    assert clamp_for(ActionKind.SET_TEMPERATURE, BEDROOM_THERMOSTAT, ELM_CLAMPS) is HEATING
    assert clamp_for(ActionKind.SET_VOLUME, KITCHEN_SPEAKER, ELM_CLAMPS) is VOLUME


@pytest.mark.parametrize("clamps", [(HEATING, BEDROOM_ONLY), (BEDROOM_ONLY, HEATING)])
def test_a_clamp_pinned_to_the_entity_wins_over_a_general_one_wherever_it_is_listed(
    clamps: tuple[NumericClamp, ...],
) -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, BEDROOM_THERMOSTAT, clamps) is BEDROOM_ONLY
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, clamps) is HEATING


def test_a_clamp_pinned_to_another_entity_does_not_apply() -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, (BEDROOM_ONLY,)) is None


def test_a_pin_follows_the_rename_proof_reference_not_the_entity_id() -> None:
    renamed = make_entity(
        "climate.upstairs", platform="demo", unique_id=BEDROOM_THERMOSTAT.ref.unique_id
    )
    same_id_other_device = make_entity("climate.bedroom_thermostat", unique_id="elm-replacement")

    assert renamed.ref == BEDROOM_THERMOSTAT.ref
    assert clamp_for(ActionKind.SET_TEMPERATURE, renamed, (BEDROOM_ONLY,)) is BEDROOM_ONLY
    assert clamp_for(ActionKind.SET_TEMPERATURE, same_id_other_device, (BEDROOM_ONLY,)) is None


def test_no_clamp_is_returned_when_none_is_configured_for_the_action() -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, ()) is None
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, (VOLUME,)) is None
    assert clamp_for(ActionKind.SET_BRIGHTNESS, LOUNGE_THERMOSTAT, ELM_CLAMPS) is None


def test_among_equal_clamps_the_first_in_the_document_wins() -> None:
    later = NumericClamp("elm.heating_later", ActionKind.SET_TEMPERATURE, 10.0, 30.0)
    also_pinned = NumericClamp(
        "elm.bedroom_later", ActionKind.SET_TEMPERATURE, 5.0, 35.0, entity=BEDROOM_THERMOSTAT.ref
    )

    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, (HEATING, later)) is HEATING
    found = clamp_for(ActionKind.SET_TEMPERATURE, BEDROOM_THERMOSTAT, (BEDROOM_ONLY, also_pinned))
    assert found is BEDROOM_ONLY


def test_twenty_eight_degrees_becomes_twenty_one_and_says_so() -> None:
    applied, adjustment = apply_clamp(28, HEATING, "make the lounge really warm")

    assert applied == 21.0
    assert adjustment == ValueAdjustment("elm.heating", requested=28.0, applied=21.0)


@pytest.mark.parametrize("transcript", ["set the heating to twenty three", "heating to 23 please"])
def test_twenty_three_is_allowed_when_the_transcript_states_it(transcript: str) -> None:
    assert apply_clamp(23, HEATING, transcript) == (23.0, None)


@pytest.mark.parametrize(
    "transcript",
    ["", "set the heating to twenty two", "keep the heating on until 23:00"],
)
def test_a_number_the_person_did_not_say_never_unlocks_the_stated_maximum(transcript: str) -> None:
    applied, adjustment = apply_clamp(23, HEATING, transcript)

    assert applied == 21.0
    assert adjustment == ValueAdjustment("elm.heating", requested=23.0, applied=21.0)


def test_a_stated_number_above_the_stated_maximum_stops_at_the_stated_maximum() -> None:
    applied, adjustment = apply_clamp(30, HEATING, "set the heating to thirty")

    assert applied == 23.0
    assert adjustment == ValueAdjustment("elm.heating", requested=30.0, applied=23.0)


def test_a_clamp_without_a_stated_maximum_ignores_what_was_said() -> None:
    strict = NumericClamp("elm.strict", ActionKind.SET_TEMPERATURE, 16.0, 21.0)

    assert apply_clamp(23, strict, "set the heating to 23")[0] == 21.0


@pytest.mark.parametrize("value", [16, 16.0, 18.5, 21, 21.0])
def test_a_value_inside_the_bounds_yields_no_adjustment(value: float) -> None:
    assert apply_clamp(value, HEATING, "") == (float(value), None)


def test_a_value_below_the_minimum_is_raised_to_it() -> None:
    applied, adjustment = apply_clamp(4, HEATING, "set the heating to four")

    assert applied == 16.0
    assert adjustment == ValueAdjustment("elm.heating", requested=4.0, applied=16.0)


def test_a_volume_is_clamped_in_percent_before_it_becomes_a_level() -> None:
    applied, adjustment = apply_clamp(80, VOLUME, "turn it up")
    planned = plan_service(ActionKind.SET_VOLUME, "media_player", applied, "%")

    assert adjustment == ValueAdjustment("elm.volume", requested=80.0, applied=40.0)
    assert planned is not None
    assert planned.data == {"volume_level": 0.4}


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 10**400])
def test_what_is_not_a_number_is_left_alone_and_then_refused_by_the_service_table(
    value: float,
) -> None:
    applied, adjustment = apply_clamp(value, HEATING, "nan inf infinity")

    assert adjustment is None
    assert applied is value
    assert plan_service(ActionKind.SET_TEMPERATURE, "climate", applied, None) is None


@pytest.mark.parametrize("value", [True, False, "35", "18", "warm", None])
def test_a_flag_or_a_text_never_becomes_a_number_on_its_way_through_a_clamp(value: Any) -> None:
    applied, adjustment = apply_clamp(value, HEATING, "one zero 35 18 warm")

    assert adjustment is None
    assert applied is value
    assert plan_service(ActionKind.SET_TEMPERATURE, "climate", applied, None) is None


@PROPERTY
@given(
    value=st.one_of(
        st.floats(allow_nan=False, allow_infinity=False), st.sampled_from([22.0, 23.0, 60.0])
    ),
    transcript=st.one_of(st.just(""), st.text(max_size=60), st.sampled_from(["23", "sixty", "60"])),
    pinned=st.booleans(),
)
def test_a_clamped_number_is_always_inside_the_owners_bounds(
    value: float, transcript: str, pinned: bool
) -> None:
    ref = EntityRef("climate", "demo", "elm-lounge-thermostat") if pinned else None
    clamp = NumericClamp("elm.any", ActionKind.SET_TEMPERATURE, 16.0, 21.0, 23.0, entity=ref)

    applied, adjustment = apply_clamp(value, clamp, transcript)

    assert clamp.minimum <= applied <= 23.0
    assert applied <= clamp.maximum or stated_by_user(value, transcript)
    assert (adjustment is None) == (applied == value)
    if adjustment is not None:
        assert (adjustment.clamp_id, adjustment.requested, adjustment.applied) == (
            "elm.any",
            value,
            applied,
        )


@PROPERTY
@given(value=st.floats(allow_nan=False, allow_infinity=False))
def test_with_nothing_said_no_number_ever_passes_the_maximum(value: float) -> None:
    applied, _ = apply_clamp(value, VOLUME, "")

    assert VOLUME.minimum <= applied <= VOLUME.maximum


# ------------------------------------------------------------------------------------------------
# The policy hash changes with everything a decision depends on, and with nothing else.
# ------------------------------------------------------------------------------------------------

SERIAL = 7
NODE = kitchen_node()
CEILING = make_entity("light.kitchen_ceiling", area="kitchen", platform="hue")
COUNTER = make_entity("light.kitchen_counter", area="kitchen", platform="hue")
THERMOSTAT = make_entity("climate.lounge_thermostat", area="lounge")
BLIND = make_entity("cover.lounge_blind", area="lounge", device_class="blind")
LIGHTS = (CEILING, COUNTER)
LIGHTS_ON = (ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING.entity_id, COUNTER.entity_id)),)
# Each variation below changes exactly ONE thing about the client, so that a field missing from
# the hash cannot hide behind another one that changed with it.
MORE_KEY_ALONE_AREAS = frozenset({AreaId("kitchen"), AreaId("study")})
FEWER_WITNESS_AREAS = frozenset({AreaId("lounge")})


def lights_hash(
    serial: int = SERIAL,
    client: Client = NODE,
    entities: tuple[Entity, ...] = LIGHTS,
    tier: Tier = Tier.KEY_ALONE,
    calls: tuple[ServiceCall, ...] = LIGHTS_ON,
) -> str:
    return policy_hash(serial, client, entities, tier, calls)


def test_equal_inputs_give_the_same_sha256_hex_digest() -> None:
    assert lights_hash() == lights_hash(client=kitchen_node())
    assert re.fullmatch(r"[0-9a-f]{64}", lights_hash())


def test_the_hash_of_a_known_decision_is_pinned() -> None:
    # Audit records are compared by this digest, so what goes into it only changes on purpose:
    # raise `_FORMAT` in the module, say so in the changelog, and then update the digest here.
    client = Client(
        ClientId("kitchen-node"),
        ClientKind.VOICE,
        frozenset({Scope.HOUSE_ACT, Scope.HOUSE_READ}),
        area=AreaId("kitchen"),
        key_alone=KeyAloneScope(
            frozenset({AreaId("kitchen")}),
            frozenset({EntityRef("light", "hue", "elm-hallway-ceiling")}),
        ),
        witness_scope=WitnessScope(
            frozenset({AreaId("lounge")}), frozenset({LabelId("elm_shared")})
        ),
        witness_pin=EntityRef("binary_sensor", "zha", "elm-kitchen-button"),
    )
    speaker = make_entity(
        "media_player.kitchen_speaker",
        area="kitchen",
        labels=["elm_shared"],
        device_class="speaker",
    )
    calls = (
        ServiceCall(
            HouseService.MEDIA_VOLUME_MUTE, (speaker.entity_id,), {"is_volume_muted": True}
        ),
        ServiceCall(
            HouseService.CLIMATE_SET_TEMPERATURE, (THERMOSTAT.entity_id,), {"temperature": 21}
        ),
    )

    digest = policy_hash(7, client, (speaker, THERMOSTAT), Tier.WITNESS, calls)

    assert digest == "9c7b98366fc78ad409bbf259ca521223501e501806b3a8341daed460f3da3a47"


def test_the_hash_changes_with_the_policy_serial() -> None:
    assert lights_hash(serial=SERIAL + 1) != lights_hash()


@pytest.mark.parametrize(
    "changed",
    [
        replace(CEILING, labels=frozenset({LabelId("haso_witness")})),
        replace(CEILING, area_id=AreaId("lounge")),
        replace(CEILING, area_id=None),
        replace(CEILING, ref=EntityRef("light", "hue", "elm-replacement-bulb")),
        replace(CEILING, ref=EntityRef("light", "intercom", CEILING.ref.unique_id)),
        replace(CEILING, device_class="door"),
    ],
    ids=["label", "area", "no-area", "unique-id", "platform", "device-class"],
)
def test_the_hash_changes_with_an_entitys_labels_area_reference_or_device_class(
    changed: Entity,
) -> None:
    assert lights_hash(entities=(changed, COUNTER)) != lights_hash()


def test_the_hash_changes_when_a_target_is_renamed_although_its_reference_stays() -> None:
    renamed = replace(CEILING, entity_id=EntityId("light.kitchen_big_light"))

    assert renamed.ref == CEILING.ref
    assert lights_hash(entities=(renamed, COUNTER)) != lights_hash()


def test_the_hash_changes_when_another_entity_now_answers_to_the_request() -> None:
    table = make_entity("light.kitchen_table", area="kitchen", platform="hue")

    assert lights_hash(entities=(CEILING, table)) != lights_hash()
    assert lights_hash(entities=(CEILING,)) != lights_hash()


@pytest.mark.parametrize(
    "changed",
    [
        replace(NODE, scopes=frozenset({Scope.HOUSE_ACT})),
        replace(NODE, key_alone=KeyAloneScope(MORE_KEY_ALONE_AREAS, NODE.key_alone.shared)),
        replace(NODE, key_alone=KeyAloneScope(NODE.key_alone.areas, frozenset())),
        replace(NODE, witness_scope=WitnessScope(FEWER_WITNESS_AREAS, NODE.witness_scope.labels)),
        replace(NODE, witness_scope=WitnessScope(NODE.witness_scope.areas, frozenset())),
        replace(NODE, key_alone=replace(NODE.key_alone, all_areas=True)),
        replace(NODE, key_alone=replace(NODE.key_alone, domains=frozenset({"light"}))),
        replace(NODE, witness_scope=replace(NODE.witness_scope, all_areas=True)),
        replace(NODE, witness_scope=replace(NODE.witness_scope, domains=frozenset({"light"}))),
        replace(NODE, witness_pin=LOUNGE_BUTTON),
        replace(NODE, witness_pin=None),
        replace(NODE, area=AreaId("study")),
        replace(NODE, client_id=ClientId("study-node")),
        replace(NODE, suspended=True),
    ],
    ids=[
        "scopes",
        "key-alone-areas",
        "shared-set",
        "witness-areas",
        "witness-labels",
        "key-alone-all-areas",
        "key-alone-domains",
        "witness-all-areas",
        "witness-domains",
        "witness-pin",
        "no-witness-pin",
        "area",
        "client-id",
        "suspended",
    ],
)
def test_the_hash_changes_with_the_clients_scopes_reach_or_witness_pin(changed: Client) -> None:
    assert lights_hash(client=changed) != lights_hash()


def test_the_hash_changes_with_the_kind_of_client_alone() -> None:
    # No scopes, because a kind limits the scopes a client may hold: this way ONLY the kind differs.
    voice = replace(NODE, scopes=frozenset(), announce_from=())  # which only a voice client takes
    operator = replace(voice, kind=ClientKind.OPERATOR)

    assert voice.kind is ClientKind.VOICE
    assert lights_hash(client=operator) != lights_hash(client=voice)


def test_the_hash_changes_with_the_tier() -> None:
    assert lights_hash(tier=Tier.WITNESS) != lights_hash()


@pytest.mark.parametrize(
    "calls",
    [
        (ServiceCall(HouseService.LIGHT_TURN_OFF, (CEILING.entity_id, COUNTER.entity_id)),),
        (ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING.entity_id,)),),
        (
            ServiceCall(
                HouseService.LIGHT_TURN_ON,
                (CEILING.entity_id, COUNTER.entity_id),
                {"brightness_pct": 40},
            ),
        ),
        (*LIGHTS_ON, *LIGHTS_ON),
        (),
    ],
    ids=["service", "targets", "data", "repeated", "none"],
)
def test_the_hash_changes_with_the_calls(calls: tuple[ServiceCall, ...]) -> None:
    assert lights_hash(calls=calls) != lights_hash()


def test_the_hash_changes_with_a_clamped_value() -> None:
    def heating(temperature: float) -> str:
        call = ServiceCall(
            HouseService.CLIMATE_SET_TEMPERATURE,
            (THERMOSTAT.entity_id,),
            {"temperature": temperature},
        )
        return policy_hash(SERIAL, NODE, (THERMOSTAT,), Tier.WITNESS, (call,))

    assert heating(21) != heating(23)
    assert heating(21) == heating(21.0)


def test_the_hash_changes_with_a_flag_in_the_call_data() -> None:
    def muted(flag: bool) -> str:
        speaker = make_entity("media_player.kitchen_speaker", area="kitchen")
        call = ServiceCall(
            HouseService.MEDIA_VOLUME_MUTE, (speaker.entity_id,), {"is_volume_muted": flag}
        )
        return policy_hash(SERIAL, NODE, (speaker,), Tier.KEY_ALONE, (call,))

    assert muted(True) != muted(False)


def test_the_order_in_which_a_resolver_lists_things_does_not_matter() -> None:
    blind_open = ServiceCall(HouseService.COVER_OPEN, (BLIND.entity_id,))
    swapped_targets = ServiceCall(
        HouseService.LIGHT_TURN_ON, (COUNTER.entity_id, CEILING.entity_id)
    )

    first = policy_hash(SERIAL, NODE, (*LIGHTS, BLIND), Tier.WITNESS, (*LIGHTS_ON, blind_open))
    second = policy_hash(
        SERIAL, NODE, (BLIND, COUNTER, CEILING), Tier.WITNESS, (blind_open, swapped_targets)
    )

    assert first == second


def test_what_no_decision_reads_does_not_change_the_hash() -> None:
    renamed = replace(
        CEILING, name="Big Light", aliases=("the big light",), supported_features=44, device_id="d1"
    )
    retuned = replace(NODE, limits=ClientLimits(act_per_minute=5), anchor=HALLWAY_CEILING)

    assert lights_hash(entities=(renamed, COUNTER)) == lights_hash()
    assert lights_hash(client=retuned) == lights_hash()


def test_no_proof_decision_request_or_idempotency_key_can_even_be_passed_in() -> None:
    assert list(inspect.signature(policy_hash).parameters) == [
        "document_serial",
        "client",
        "entities",
        "tier",
        "calls",
    ]

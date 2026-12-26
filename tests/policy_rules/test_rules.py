"""The pure rules under the engine: the tier by entity count, the clamps and the policy hash."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    ActionKind,
    AreaId,
    ClampKind,
    Client,
    ClientConfirm,
    ClientId,
    ClientKind,
    ClientLimits,
    Entity,
    EntityId,
    EntityLimits,
    EntityRef,
    HouseService,
    JsonValue,
    KeyAloneScope,
    LabelId,
    ManyWithoutWitness,
    NumericClamp,
    RoutineId,
    Scope,
    ServiceCall,
    Tier,
    ValueAdjustment,
    WeatherConfig,
    WitnessScope,
    clamp_for,
)
from haso_house.policy.rules import (
    _FORMAT,  # pyright: ignore[reportPrivateUsage]  # pinned beside the digest it belongs to
    apply_clamp,
    policy_hash,
    stated_by_user,
    tier_for_count,
)
from haso_house.service_table import plan_service
from haso_house.testing import (
    ELM_WEATHER,
    HALLWAY_CEILING,
    LOUNGE_BUTTON,
    elm_policy,
    kitchen_node,
    make_entity,
)

# ------------------------------------------------------------------------------------------------
# The number of resolved entities alone places a call in a tier, or in none.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "tier"),
    [
        (0, None),
        (1, Tier.KEY_ALONE),
        (6, Tier.KEY_ALONE),
        (7, Tier.WITNESS),
        (12, Tier.WITNESS),
        (13, None),
    ],
)
def test_the_entity_count_alone_places_a_call_in_a_tier_or_in_none(
    count: int, tier: Tier | None
) -> None:
    assert tier_for_count(count, EntityLimits()) is tier


@pytest.mark.parametrize(
    ("limits", "count", "tier"),
    [
        # the owner's caps, each met below, at and above its bound
        (EntityLimits(16, 20), 15, Tier.KEY_ALONE),
        (EntityLimits(16, 20), 16, Tier.KEY_ALONE),
        (EntityLimits(16, 20), 17, Tier.WITNESS),
        (EntityLimits(16, 20), 19, Tier.WITNESS),
        (EntityLimits(16, 20), 20, Tier.WITNESS),
        (EntityLimits(16, 20), 21, None),
        (EntityLimits(3, 12), 3, Tier.KEY_ALONE),
        (EntityLimits(3, 12), 4, Tier.WITNESS),
        (EntityLimits(8, 8), 8, Tier.KEY_ALONE),  # no room between the caps: never a witness
        (EntityLimits(8, 8), 9, None),
        (EntityLimits(32, 64), 32, Tier.KEY_ALONE),
        (EntityLimits(32, 64), 64, Tier.WITNESS),
        (EntityLimits(32, 64), 65, None),
    ],
)
def test_the_caps_the_owner_chose_move_both_boundaries(
    limits: EntityLimits, count: int, tier: Tier | None
) -> None:
    assert tier_for_count(count, limits) is tier


# ------------------------------------------------------------------------------------------------
# Clamps bring a requested number inside the owner's bounds; only spoken numbers reach higher.
# ------------------------------------------------------------------------------------------------

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=400)

ELM_CLAMPS = elm_policy().clamps
HEATING, VOLUME, WHITE = ELM_CLAMPS
LOUNGE_THERMOSTAT = make_entity("climate.lounge_thermostat", area="lounge")
BEDROOM_THERMOSTAT = make_entity("climate.bedroom_thermostat", area="bedroom")
KITCHEN_SPEAKER = make_entity("media_player.kitchen_speaker", area="kitchen")
LOUNGE_LAMP = make_entity("light.lounge_lamp", area="lounge")
BEDROOM_ONLY = NumericClamp(
    "elm.bedroom_heating", ClampKind.SET_TEMPERATURE, 15.0, 19.0, entity=BEDROOM_THERMOSTAT.ref
)


LATER = NumericClamp("elm.heating_later", ClampKind.SET_TEMPERATURE, 10.0, 30.0)
T, V, B, W = (
    ClampKind.SET_TEMPERATURE,
    ClampKind.SET_VOLUME,
    ClampKind.SET_BRIGHTNESS,
    ClampKind.SET_COLOR_TEMP,
)


@pytest.mark.parametrize(
    ("kind", "entity", "clamps", "found"),
    [
        pytest.param(T, LOUNGE_THERMOSTAT, ELM_CLAMPS, HEATING, id="a general clamp"),
        pytest.param(T, BEDROOM_THERMOSTAT, ELM_CLAMPS, HEATING, id="for every target"),
        pytest.param(V, KITCHEN_SPEAKER, ELM_CLAMPS, VOLUME, id="of its own action"),
        pytest.param(T, BEDROOM_THERMOSTAT, (HEATING, BEDROOM_ONLY), BEDROOM_ONLY, id="pin wins"),
        pytest.param(T, BEDROOM_THERMOSTAT, (BEDROOM_ONLY, HEATING), BEDROOM_ONLY, id="pin first"),
        pytest.param(T, LOUNGE_THERMOSTAT, (BEDROOM_ONLY, HEATING), HEATING, id="another's pin"),
        pytest.param(T, LOUNGE_THERMOSTAT, (BEDROOM_ONLY,), None, id="only another's pin"),
        pytest.param(T, LOUNGE_THERMOSTAT, (), None, id="no clamp at all"),
        pytest.param(T, LOUNGE_THERMOSTAT, (VOLUME,), None, id="a clamp of another action"),
        pytest.param(B, LOUNGE_THERMOSTAT, ELM_CLAMPS, None, id="unbounded"),
        pytest.param(B, LOUNGE_LAMP, ELM_CLAMPS, None, id="a white bounds no brightness"),
        pytest.param(W, LOUNGE_LAMP, ELM_CLAMPS, WHITE, id="a white of its own"),
        # The file parser refuses two clamps for one target; the type does not, so: the first.
        pytest.param(T, LOUNGE_THERMOSTAT, (HEATING, LATER), HEATING, id="the first of two equals"),
    ],
)
def test_the_clamp_of_a_target_is_the_one_pinned_to_it_or_else_the_general_one(
    kind: ClampKind, entity: Entity, clamps: tuple[NumericClamp, ...], found: NumericClamp | None
) -> None:
    assert clamp_for(kind, entity, clamps) is found


def test_a_pin_follows_the_rename_proof_reference_not_the_entity_id() -> None:
    renamed = make_entity(
        "climate.upstairs", platform="demo", unique_id=BEDROOM_THERMOSTAT.ref.unique_id
    )
    same_id_other_device = make_entity("climate.bedroom_thermostat", unique_id="elm-replacement")

    assert renamed.ref == BEDROOM_THERMOSTAT.ref
    assert clamp_for(ClampKind.SET_TEMPERATURE, renamed, (BEDROOM_ONLY,)) is BEDROOM_ONLY
    assert clamp_for(ClampKind.SET_TEMPERATURE, same_id_other_device, (BEDROOM_ONLY,)) is None


STRICT = NumericClamp("elm.strict", ClampKind.SET_TEMPERATURE, 16.0, 21.0)
"""Elm's heating clamp without its `stated_max`: what was said changes nothing."""


@pytest.mark.parametrize(
    ("value", "clamp", "transcript", "applied"),
    [
        pytest.param(28, HEATING, "make the lounge really warm", 21.0, id="28 becomes 21"),
        pytest.param(23, HEATING, "set the heating to twenty three", 23.0, id="23, said in words"),
        pytest.param(23, HEATING, "heating to 23 please", 23.0, id="23, said in digits"),
        pytest.param(23, HEATING, "", 21.0, id="23, and nothing was said"),
        pytest.param(23, HEATING, "set the heating to twenty two", 21.0, id="another number"),
        pytest.param(23, HEATING, "keep the heating on until 23:00", 21.0, id="a time of day"),
        pytest.param(30, HEATING, "set the heating to thirty", 23.0, id="stated, above the top"),
        pytest.param(23, STRICT, "set the heating to 23", 21.0, id="no stated maximum"),
        pytest.param(4, HEATING, "set the heating to four", 16.0, id="below the minimum"),
        *(pytest.param(v, HEATING, "", float(v), id=f"{v} is inside") for v in (16, 18.5, 21.0)),
    ],
)
def test_a_number_is_brought_inside_the_bounds_and_the_change_is_reported(
    value: float, clamp: NumericClamp, transcript: str, applied: float
) -> None:
    changed = None if applied == value else ValueAdjustment(clamp.clamp_id, float(value), applied)

    assert apply_clamp(value, clamp, transcript) == (applied, changed)


def test_a_volume_is_clamped_in_percent_before_it_becomes_a_level() -> None:
    applied, adjustment = apply_clamp(80, VOLUME, "turn it up")
    planned = plan_service(ActionKind.SET_VOLUME, "media_player", applied, "%")

    assert adjustment == ValueAdjustment("elm.volume", requested=80.0, applied=40.0)
    assert planned is not None
    assert planned.data == {"volume_level": 0.4}


@pytest.mark.parametrize("value", [math.nan, math.inf, 10**400, True, "35", "warm", None])
def test_what_is_no_finite_number_is_left_alone_and_then_refused_by_the_service_table(
    value: Any,
) -> None:
    # A flag or a text never becomes a number on its way through a clamp, whatever was said.
    applied, adjustment = apply_clamp(value, HEATING, "nan inf infinity one zero 35 18 warm")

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
    clamp = NumericClamp("elm.any", ClampKind.SET_TEMPERATURE, 16.0, 21.0, 23.0, entity=ref)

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


# ------------------------------------------------------------------------------------------------
# The policy hash changes with everything a decision depends on, and with nothing else.
# ------------------------------------------------------------------------------------------------

SERIAL = 7
DEFAULTS = EntityLimits()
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
    limits: EntityLimits = DEFAULTS,
    weather: WeatherConfig | None = None,
) -> str:
    return policy_hash(serial, client, entities, tier, calls, limits, weather)


def test_equal_inputs_give_the_same_sha256_hex_digest() -> None:
    assert lights_hash() == lights_hash(client=kitchen_node())
    assert re.fullmatch(r"[0-9a-f]{64}", lights_hash())


def test_the_hash_of_a_known_decision_is_pinned() -> None:
    """Pins the digest of one fixed decision TOGETHER with the format number it was made under.

    A confirmation is bound to this digest and the audit records carry it, so what goes into it
    changes only on purpose. When this fails because the inputs of the hash changed on purpose:
    raise `_FORMAT` in `src/haso_house/policy/rules.py`, add the changelog line, and then update
    the pinned digest. A new digest beside an OLD format number is the mistake this pair is here
    to show.
    """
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

    digest = policy_hash(7, client, (speaker, THERMOSTAT), Tier.WITNESS, calls, DEFAULTS)

    pinned = (6, "b7d5794978297878cc43c99ba1dd12d05382ec79255df6ec04defe2ffa1a8e90")
    assert (_FORMAT, digest) == pinned


def changed_entity(**changes: Any) -> dict[str, Any]:
    return {"entities": (replace(CEILING, **changes), COUNTER)}


def changed_client(**changes: Any) -> dict[str, Any]:
    return {"client": replace(NODE, **changes)}


def lights_on(*targets: Entity, **data: JsonValue) -> dict[str, Any]:
    ids = tuple(target.entity_id for target in targets)
    return {"calls": (ServiceCall(HouseService.LIGHT_TURN_ON, ids, data),)}


TABLE = make_entity("light.kitchen_table", area="kitchen", platform="hue")
LIGHTS_OFF = ServiceCall(HouseService.LIGHT_TURN_OFF, (CEILING.entity_id, COUNTER.entity_id))
ALL_KEY_ALONE = replace(NODE.key_alone, all_areas=True)
ONLY_LIGHTS_ALONE = replace(NODE.key_alone, domains=frozenset({"light"}))
ALL_WITNESS = replace(NODE.witness_scope, all_areas=True)
ONLY_LIGHTS_WITNESS = replace(NODE.witness_scope, domains=frozenset({"light"}))
WHAT_A_DECISION_DEPENDS_ON: dict[str, dict[str, Any]] = {
    "the policy serial": {"serial": SERIAL + 1},
    "the policy's key-alone cap": {"limits": EntityLimits(key_alone_max_entities=7)},
    "the policy's witness cap": {"limits": EntityLimits(witness_max_entities=13)},
    "the policy's weather entity": {"weather": ELM_WEATHER},
    "whether many at once is asked or refused": {
        "limits": EntityLimits(many_without_witness=ManyWithoutWitness.REFUSE)
    },
    "the tier": {"tier": Tier.WITNESS},
    # the targets, as the NEVER list, the scopes and the tiers read them
    "entity: label": changed_entity(labels=frozenset({LabelId("haso_witness")})),
    "entity: area": changed_entity(area_id=AreaId("lounge")),
    "entity: no area": changed_entity(area_id=None),
    "entity: unique id": changed_entity(ref=EntityRef("light", "hue", "elm-replacement-bulb")),
    "entity: platform": changed_entity(ref=EntityRef("light", "intercom", CEILING.ref.unique_id)),
    "entity: device class": changed_entity(device_class="door"),
    "entity: renamed, although its reference stays": changed_entity(
        entity_id=EntityId("light.kitchen_big_light")
    ),
    "entity: another one now answers to the request": {"entities": (CEILING, TABLE)},
    "entity: one fewer": {"entities": (CEILING,)},
    # the client: each row changes exactly ONE thing about it
    "client: scopes": changed_client(scopes=frozenset({Scope.HOUSE_ACT})),
    "client: key-alone areas": changed_client(
        key_alone=KeyAloneScope(MORE_KEY_ALONE_AREAS, NODE.key_alone.shared)
    ),
    "client: shared set": changed_client(
        key_alone=KeyAloneScope(NODE.key_alone.areas, frozenset())
    ),
    "client: witness areas": changed_client(
        witness_scope=WitnessScope(FEWER_WITNESS_AREAS, NODE.witness_scope.labels)
    ),
    "client: witness labels": changed_client(
        witness_scope=WitnessScope(NODE.witness_scope.areas, frozenset())
    ),
    "client: key-alone all areas": changed_client(key_alone=ALL_KEY_ALONE),
    "client: key-alone domains": changed_client(key_alone=ONLY_LIGHTS_ALONE),
    "client: its own key-alone cap": changed_client(
        key_alone=replace(NODE.key_alone, max_entities=4)
    ),
    "client: witness all areas": changed_client(witness_scope=ALL_WITNESS),
    "client: witness domains": changed_client(witness_scope=ONLY_LIGHTS_WITNESS),
    "client: witness pin": changed_client(witness_pin=LOUNGE_BUTTON),
    "client: no witness pin": changed_client(witness_pin=None),
    "client: area": changed_client(area=AreaId("study")),
    "client: id": changed_client(client_id=ClientId("study-node")),
    "client: suspended": changed_client(suspended=True),
    "client: asked first before a routine": changed_client(confirm=ClientConfirm.ROUTINES),
    "client: its own list of routines": changed_client(
        routines=frozenset({RoutineId("goodnight")})
    ),
    "client: no routine at all": changed_client(routines=frozenset[RoutineId]()),
    # the calls that would run
    "calls: service": {"calls": (LIGHTS_OFF,)},
    "calls: targets": lights_on(CEILING),
    "calls: data": lights_on(CEILING, COUNTER, brightness_pct=40),
    "calls: repeated": {"calls": (*LIGHTS_ON, *LIGHTS_ON)},
    "calls: none": {"calls": ()},
}


def test_the_hash_tells_the_two_words_of_confirm_apart() -> None:
    before_a_routine, always = (
        lights_hash(client=replace(NODE, confirm=confirm)) for confirm in ClientConfirm
    )

    assert before_a_routine != always


@pytest.mark.parametrize("changed", WHAT_A_DECISION_DEPENDS_ON)
def test_the_hash_changes_with_everything_a_decision_depends_on(changed: str) -> None:
    assert lights_hash(**WHAT_A_DECISION_DEPENDS_ON[changed]) != lights_hash()


def test_the_hash_changes_with_the_kind_of_client_alone() -> None:
    # No scopes, because a kind limits the scopes a client may hold: this way ONLY the kind differs.
    voice = replace(NODE, scopes=frozenset(), announce_from=())  # which only a voice client takes
    operator = replace(voice, kind=ClientKind.OPERATOR)

    assert voice.kind is ClientKind.VOICE
    assert lights_hash(client=operator) != lights_hash(client=voice)


def test_the_hash_tells_the_values_of_the_call_data_apart_and_21_from_21_0_not() -> None:
    speaker = make_entity("media_player.kitchen_speaker", area="kitchen")

    def hashed(service: HouseService, entity: Entity, **data: JsonValue) -> str:
        call = ServiceCall(service, (entity.entity_id,), data)
        return policy_hash(SERIAL, NODE, (entity,), Tier.WITNESS, (call,), DEFAULTS)

    def heating(temperature: float) -> str:
        return hashed(HouseService.CLIMATE_SET_TEMPERATURE, THERMOSTAT, temperature=temperature)

    def muted(flag: bool) -> str:
        return hashed(HouseService.MEDIA_VOLUME_MUTE, speaker, is_volume_muted=flag)

    assert heating(21) != heating(23)  # a clamped value is another decision
    assert heating(21) == heating(21.0)
    assert muted(True) != muted(False)


def test_the_order_in_which_a_resolver_lists_things_does_not_matter() -> None:
    blind_open = ServiceCall(HouseService.COVER_OPEN, (BLIND.entity_id,))
    swapped_targets = ServiceCall(
        HouseService.LIGHT_TURN_ON, (COUNTER.entity_id, CEILING.entity_id)
    )

    first = policy_hash(
        SERIAL, NODE, (*LIGHTS, BLIND), Tier.WITNESS, (*LIGHTS_ON, blind_open), DEFAULTS
    )
    second = policy_hash(
        SERIAL,
        NODE,
        (BLIND, COUNTER, CEILING),
        Tier.WITNESS,
        (blind_open, swapped_targets),
        DEFAULTS,
    )

    assert first == second


def test_the_days_of_another_time_zone_are_another_weather_and_another_hash() -> None:
    elsewhere = replace(ELM_WEATHER, timezone="Pacific/Auckland")

    assert lights_hash(weather=elsewhere) != lights_hash(weather=ELM_WEATHER)


def test_what_no_decision_reads_does_not_change_the_hash() -> None:
    renamed = replace(
        CEILING, name="Big Light", aliases=("the big light",), supported_features=44, device_id="d1"
    )
    retuned = replace(NODE, limits=ClientLimits(act_per_minute=5), anchor=HALLWAY_CEILING)

    assert lights_hash(entities=(renamed, COUNTER)) == lights_hash()
    assert lights_hash(client=retuned) == lights_hash()

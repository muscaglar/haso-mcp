"""The policy hash changes with everything a decision depends on, and with nothing else."""

from __future__ import annotations

import inspect
import re
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.clients import (
    Client,
    ClientKind,
    ClientLimits,
    KeyAloneScope,
    WitnessScope,
)
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.ids import AreaId, ClientId, EntityId, LabelId
from haso_house.domain.scopes import Scope
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.domain.tiers import Tier
from haso_house.policy.hashing import policy_hash
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import HALLWAY_CEILING, LOUNGE_BUTTON, kitchen_node

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=200)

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

    assert digest == "84ff1cb3840fd101ef814d7ba476c369d190b708f4f80a9d38f80fd435116670"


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
    voice = replace(NODE, scopes=frozenset())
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


@PROPERTY
@given(order=st.permutations([CEILING, COUNTER, THERMOSTAT, BLIND]))
def test_any_order_of_the_same_entities_gives_the_same_hash(order: list[Entity]) -> None:
    expected = policy_hash(SERIAL, NODE, (CEILING, COUNTER, THERMOSTAT, BLIND), Tier.WITNESS, ())

    assert policy_hash(SERIAL, NODE, order, Tier.WITNESS, ()) == expected


@PROPERTY
@given(first=st.integers(min_value=0), second=st.integers(min_value=0))
def test_two_serials_share_a_hash_only_when_they_are_equal(first: int, second: int) -> None:
    assert (lights_hash(serial=first) == lights_hash(serial=second)) == (first == second)

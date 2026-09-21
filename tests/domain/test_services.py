"""The frozen service table is a security contract; these tests pin it."""

from __future__ import annotations

import pytest

from haso_house.domain.clients import WITNESS_PIN_DOMAIN
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.never import NEVER_SERVICE_DOMAINS
from haso_house.domain.services import (
    HVAC_MODES,
    SERVICE_DATA,
    TARGET_KEYS,
    DataField,
    HouseService,
    ServiceCall,
)

CEILING = EntityId("light.kitchen_ceiling")
LAMP = EntityId("light.lounge_lamp")


def test_the_table_is_exactly_the_nineteen_reviewed_services() -> None:
    assert sorted(service.dotted for service in HouseService) == [
        "climate.set_hvac_mode",
        "climate.set_temperature",
        "cover.close_cover",
        "cover.open_cover",
        "cover.set_cover_position",
        "cover.stop_cover",
        "light.turn_off",
        "light.turn_on",
        "media_player.media_next_track",
        "media_player.media_pause",
        "media_player.media_play",
        "media_player.media_previous_track",
        "media_player.media_stop",
        "media_player.volume_mute",
        "media_player.volume_set",
        "scene.turn_on",
        "script.turn_on",
        "vacuum.return_to_base",
        "vacuum.start",
    ]


def test_no_service_of_the_table_belongs_to_a_never_domain() -> None:
    assert not {service.domain for service in HouseService} & NEVER_SERVICE_DOMAINS


@pytest.mark.parametrize("domain", ["lock", "homeassistant", "hassio", "shell_command", "update"])
def test_the_dangerous_domains_are_on_the_never_list(domain: str) -> None:
    assert domain in NEVER_SERVICE_DOMAINS


def test_a_service_knows_its_domain_service_and_dotted_name() -> None:
    assert HouseService.MEDIA_NEXT.domain == "media_player"
    assert HouseService.MEDIA_NEXT.service == "media_next_track"
    assert HouseService.MEDIA_NEXT.dotted == "media_player.media_next_track"


def test_a_call_needs_at_least_one_explicit_target() -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, ())


def test_a_call_cannot_target_an_entity_of_another_domain() -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, EntityId("lock.front_door")))


@pytest.mark.parametrize("entity_id", ["all", "light.*", "light.Kitchen", "light.a b", "light."])
def test_a_target_is_always_one_concrete_entity_id(entity_id: str) -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId(entity_id),))


@pytest.mark.parametrize("key", sorted(TARGET_KEYS))
def test_a_call_cannot_be_widened_through_its_data(key: str) -> None:
    # Home Assistant merges target and data: `area_id` in the data would reach a whole room
    # after policy had checked one lamp.
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING,), {key: "bedroom"})


def test_no_service_lists_a_target_key_as_data() -> None:
    assert set(SERVICE_DATA) == set(HouseService)
    assert not {key for fields in SERVICE_DATA.values() for key in fields} & TARGET_KEYS


def test_a_key_alone_set_point_cannot_smuggle_a_mode_change() -> None:
    thermostat = EntityId("climate.lounge_thermostat")

    with pytest.raises(InvalidValueError):
        ServiceCall(
            HouseService.CLIMATE_SET_TEMPERATURE,
            (thermostat,),
            {"temperature": 20, "hvac_mode": "heat"},
        )


@pytest.mark.parametrize(
    ("service", "entity_id", "data"),
    [
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": 101}),
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": "40"}),
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": True}),
        (HouseService.LIGHT_TURN_OFF, "light.kitchen_ceiling", {"transition": 2}),
        (HouseService.MEDIA_VOLUME_SET, "media_player.kitchen_speaker", {"volume_level": 40}),
        (HouseService.MEDIA_VOLUME_SET, "media_player.kitchen_speaker", {}),
        (HouseService.MEDIA_VOLUME_MUTE, "media_player.kitchen_speaker", {"is_volume_muted": 1}),
        (HouseService.CLIMATE_SET_HVAC_MODE, "climate.lounge_thermostat", {"hvac_mode": "boil"}),
        (HouseService.CLIMATE_SET_HVAC_MODE, "climate.lounge_thermostat", {"hvac_mode": 3}),
        (HouseService.COVER_SET_POSITION, "cover.lounge_blind", {"position": -1}),
    ],
)
def test_data_outside_the_table_is_refused(
    service: HouseService, entity_id: str, data: dict[str, JsonValue]
) -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(service, (EntityId(entity_id),), data)


def test_every_documented_data_key_is_accepted_inside_its_range() -> None:
    speaker = (EntityId("media_player.kitchen_speaker"),)
    thermostat = (EntityId("climate.lounge_thermostat"),)

    ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING,))
    ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING,), {"brightness_pct": 0})
    ServiceCall(HouseService.MEDIA_VOLUME_SET, speaker, {"volume_level": 0.4})
    ServiceCall(HouseService.MEDIA_VOLUME_MUTE, speaker, {"is_volume_muted": False})
    ServiceCall(HouseService.CLIMATE_SET_TEMPERATURE, thermostat, {"temperature": 20.5})
    for mode in HVAC_MODES:
        ServiceCall(HouseService.CLIMATE_SET_HVAC_MODE, thermostat, {"hvac_mode": mode})
    ServiceCall(
        HouseService.COVER_SET_POSITION, (EntityId("cover.lounge_blind"),), {"position": 100}
    )


def test_a_refusal_never_repeats_the_offending_value() -> None:
    with pytest.raises(InvalidValueError) as refusal:
        ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING,), {"brightness_pct": 123456})

    assert "123456" not in str(refusal.value)


def test_a_data_field_is_a_number_a_flag_or_a_word() -> None:
    assert DataField(0, 100).accepts(50)
    assert not DataField(0, 100).accepts(None)
    assert DataField(flag=True).accepts(True)
    assert not DataField(flag=True).accepts("true")
    assert DataField(words=frozenset({"heat"})).accepts("heat")
    assert not DataField(words=frozenset({"heat"})).accepts("cool")


def test_nothing_in_the_table_can_press_a_witness_button() -> None:
    # A witness pin is always a binary_sensor. No service targets that domain, so a stolen key
    # can never confirm its own challenge through this server.
    assert WITNESS_PIN_DOMAIN not in {service.domain for service in HouseService}


def test_service_data_is_frozen_and_detached_from_the_callers_dict() -> None:
    data = {"brightness_pct": 40}
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING,), data)
    data["brightness_pct"] = 100

    assert call.data["brightness_pct"] == 40
    with pytest.raises(TypeError):
        call.data["brightness_pct"] = 100  # type: ignore[index]  # the assignment is the test


def test_a_call_can_be_narrowed_to_one_of_its_targets() -> None:
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, LAMP), {"brightness_pct": 40})

    single = call.for_entity(LAMP)

    assert single.entity_ids == (LAMP,)
    assert single.data == call.data
    with pytest.raises(InvalidValueError):
        call.for_entity(EntityId("light.attic"))

"""The frozen service table is a security contract; these tests pin it."""

from __future__ import annotations

import pytest

from haso_house.domain import (
    SERVICE_DATA,
    TARGET_KEYS,
    EntityId,
    HouseService,
    InvalidValueError,
    JsonValue,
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


def test_a_call_cannot_target_an_entity_of_another_domain() -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, EntityId("lock.front_door")))


def test_no_service_lists_a_target_key_as_data() -> None:
    assert set(SERVICE_DATA) == set(HouseService)
    assert not {key for fields in SERVICE_DATA.values() for key in fields} & TARGET_KEYS


@pytest.mark.parametrize(
    ("service", "entity_id", "data"),
    [
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": 101}),
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": "40"}),
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": True}),
        (HouseService.LIGHT_TURN_ON, "light.kitchen_ceiling", {"brightness_pct": None}),
        (HouseService.LIGHT_TURN_OFF, "light.kitchen_ceiling", {"transition": 2}),
        (HouseService.MEDIA_VOLUME_SET, "media_player.kitchen_speaker", {"volume_level": 40}),
        (HouseService.MEDIA_VOLUME_SET, "media_player.kitchen_speaker", {}),
        (HouseService.MEDIA_VOLUME_MUTE, "media_player.kitchen_speaker", {"is_volume_muted": 1}),
        (
            HouseService.MEDIA_VOLUME_MUTE,
            "media_player.kitchen_speaker",
            {"is_volume_muted": "true"},
        ),
        (HouseService.CLIMATE_SET_TEMPERATURE, "climate.lounge_thermostat", {"temperature": 121}),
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

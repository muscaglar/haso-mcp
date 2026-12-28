"""The frozen service table is a security contract; these tests pin it, and the calls beside it."""

from __future__ import annotations

import ast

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
from tests.meta.source_scan import SRC

CEILING = EntityId("light.kitchen_ceiling")
LAMP = EntityId("light.lounge_lamp")
CODEC = SRC / "haso_house" / "ha" / "commands"
"""The one package that may write a Home Assistant command: `tests/meta` keeps the others out."""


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


def _as_written(literal: ast.Dict) -> dict[str, str]:
    """A dict literal as its source text, key by key; a `**spread` has no key and is left out."""
    pairs = zip(literal.keys, literal.values, strict=True)
    return {ast.unparse(key): ast.unparse(value) for key, value in pairs if key is not None}


def test_beside_the_table_the_codec_writes_the_documented_service_calls_and_no_other() -> None:
    """Pins, as a SET, the service calls the server can make OUTSIDE the frozen table.

    They are read from the source of the codec, not from requests a test thought of building, so
    a new request type, a new branch and a new helper all show. Each value is compared as it is
    WRITTEN: a literal in its quotes, anything else as the expression it is.

    When this fails, the server can call something it could not call before. A new pair is a
    contract change, not a line to add here in passing: first docs/CONTRACTS.md and "A service,
    or a domain" of docs/MAINTAINING.md, a CHANGELOG entry marked **contract**, and a security
    review of the pair, as for a new member of the table.
    """
    nodes = [
        node
        for path in sorted(CODEC.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
    ]
    literals = [_as_written(node) for node in nodes if isinstance(node, ast.Dict)]
    frames = [frame for frame in literals if frame.get("'type'") == "'call_service'"]
    handed_to_todo = {
        ast.unparse(node.args[1])
        for node in nodes
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_todo"
    }
    named = [
        node for node in nodes if isinstance(node, ast.Constant) and node.value == "call_service"
    ]

    assert sorted((frame.get("'domain'", ""), frame.get("'service'", "")) for frame in frames) == [
        ("'calendar'", "'get_events'"),
        ("'notify'", "request.action"),  # a phone household.yaml names: `PhoneHa`
        ("'script'", "'turn_on'"),  # the ONE speech script household.yaml names: speech.py
        ("'todo'", "service"),  # `_todo`, which is handed the three services below
        ("'weather'", "'get_forecasts'"),
        ("service.domain", "service.service"),  # a member of the table: `_frozen_service`
    ]
    assert handed_to_todo == {"'get_items'", "'add_item'", "'update_item'"}
    assert len(named) == len(frames), "a `call_service` that is not the type of a frame literal"


def test_a_call_cannot_target_an_entity_of_another_domain() -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING, EntityId("lock.front_door")))


@pytest.mark.parametrize("entity_id", ["all", "light.*"])
def test_a_target_is_always_one_concrete_entity_id(entity_id: str) -> None:
    # Home Assistant's two ways to mean "everything". What else is no entity id: test_ids_and_json.
    with pytest.raises(InvalidValueError):
        ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId(entity_id),))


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
        (HouseService.SCRIPT_TURN_ON, "script.fountain_off", {"minutes": 0}),
        (HouseService.SCRIPT_TURN_ON, "script.fountain_off", {"minutes": 10081}),
        (HouseService.SCRIPT_TURN_ON, "script.fountain_off", {"minutes": 90.5}),
        (HouseService.SCRIPT_TURN_ON, "script.fountain_off", {"minutes": "360"}),
        (HouseService.SCRIPT_TURN_ON, "script.fountain_off", {"variables": {"minutes": 360}}),
    ],
)
def test_data_outside_the_table_is_refused(
    service: HouseService, entity_id: str, data: dict[str, JsonValue]
) -> None:
    with pytest.raises(InvalidValueError):
        ServiceCall(service, (EntityId(entity_id),), data)


def test_a_script_is_called_with_nothing_or_with_whole_minutes_up_to_a_week() -> None:
    script = (EntityId("script.fountain_off"),)

    for data in ({}, {"minutes": 1}, {"minutes": 10080}):
        assert dict(ServiceCall(HouseService.SCRIPT_TURN_ON, script, data).data) == data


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

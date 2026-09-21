"""The service table turns an action kind and a domain into one frozen service, or into nothing."""

from __future__ import annotations

import math
from types import MappingProxyType

import pytest

from haso_house import service_table
from haso_house.domain.actions import ActionKind
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.never import NEVER_SERVICE_DOMAINS
from haso_house.domain.services import SERVICE_DATA, DataField, HouseService, ServiceCall
from haso_house.service_table import PlannedService, plan_service, routine_service
from tests.policy_rules.reviewed_table import SUPPORTED

K = ActionKind
S = HouseService

VALUE_FOR_KIND = {kind: value for kind, _, value, _, _ in SUPPORTED}

DOMAINS = sorted(
    {service.domain for service in HouseService}
    | NEVER_SERVICE_DOMAINS
    | {"switch", "fan", "binary_sensor", "sensor", "person", "input_boolean", "humidifier", ""}
)


@pytest.mark.parametrize(("kind", "domain", "value", "service", "data"), SUPPORTED)
def test_each_supported_pair_becomes_its_service_with_home_assistants_field_names(
    kind: ActionKind,
    domain: str,
    value: float | str | None,
    service: HouseService,
    data: dict[str, JsonValue],
) -> None:
    planned = plan_service(kind, domain, value, None)

    assert planned is not None
    assert planned == PlannedService(service, data)
    assert ServiceCall(service, (EntityId(f"{domain}.elm_target"),), planned.data).data == data


def test_every_kind_and_domain_maps_into_the_frozen_table_or_to_nothing() -> None:
    supported: set[tuple[ActionKind, str]] = set()
    for kind in ActionKind:
        for domain in DOMAINS:
            planned = plan_service(kind, domain, VALUE_FOR_KIND[kind], None)
            if planned is not None:
                assert isinstance(planned.service, HouseService)
                assert planned.service.domain == domain
                supported.add((kind, domain))

    assert supported == {(kind, domain) for kind, domain, _, _, _ in SUPPORTED}


def test_every_action_kind_is_served_for_at_least_one_domain() -> None:
    assert {kind for kind, _, _, _, _ in SUPPORTED} == set(ActionKind)


@pytest.mark.parametrize("domain", sorted(NEVER_SERVICE_DOMAINS))
def test_no_kind_lands_in_a_never_service_domain(domain: str) -> None:
    for kind in ActionKind:
        assert plan_service(kind, domain, VALUE_FOR_KIND[kind], None) is None


def test_act_can_never_yield_a_script_call() -> None:
    for kind in ActionKind:
        assert plan_service(kind, "script", VALUE_FOR_KIND[kind], None) is None


def test_a_script_row_added_to_the_table_by_mistake_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    edited = {(K.TURN_ON, "script"): (S.SCRIPT_TURN_ON, None)}
    monkeypatch.setattr(service_table, "_TABLE", edited)

    assert plan_service(K.TURN_ON, "script", None, None) is None


def test_a_routine_is_the_only_way_to_script_turn_on() -> None:
    assert routine_service() is HouseService.SCRIPT_TURN_ON


def test_turning_on_a_scene_activates_the_scene_not_a_light() -> None:
    planned = plan_service(K.TURN_ON, "scene", None, None)

    assert planned is not None
    assert planned.service is HouseService.SCENE_TURN_ON


@pytest.mark.parametrize(("percent", "level"), [(0, 0.0), (40, 0.4), (33, 0.33), (100, 1.0)])
def test_a_volume_in_percent_becomes_a_volume_level_between_zero_and_one(
    percent: float, level: float
) -> None:
    planned = plan_service(K.SET_VOLUME, "media_player", percent, "%")

    assert planned is not None
    assert planned.data == {"volume_level": level}


@pytest.mark.parametrize(
    ("kind", "domain", "value"),
    [
        (K.SET_BRIGHTNESS, "light", 100.5),
        (K.SET_BRIGHTNESS, "light", -1),
        (K.SET_VOLUME, "media_player", 101),
        (K.SET_VOLUME, "media_player", -0.5),
        (K.SET_POSITION, "cover", 150),
        (K.SET_TEMPERATURE, "climate", 121),
        (K.SET_TEMPERATURE, "climate", -31),
        (K.SET_TEMPERATURE, "climate", math.nan),
        (K.SET_TEMPERATURE, "climate", math.inf),
        (K.SET_VOLUME, "media_player", -math.inf),
        (K.SET_TEMPERATURE, "climate", 10**400),
        (K.SET_POSITION, "cover", -(10**400)),
    ],
)
def test_a_value_outside_its_fields_range_is_unsupported_and_never_an_exception(
    kind: ActionKind, domain: str, value: float
) -> None:
    assert plan_service(kind, domain, value, None) is None


@pytest.mark.parametrize(
    ("kind", "domain", "value"),
    [
        (K.SET_TEMPERATURE, "climate", None),
        (K.SET_TEMPERATURE, "climate", "21"),
        (K.SET_BRIGHTNESS, "light", True),
        (K.SET_VOLUME, "media_player", "loud"),
        (K.SET_HVAC_MODE, "climate", "sauna"),
        (K.SET_HVAC_MODE, "climate", 3),
        (K.SET_HVAC_MODE, "climate", None),
    ],
)
def test_a_missing_or_mistyped_value_is_unsupported(
    kind: ActionKind, domain: str, value: float | str | None
) -> None:
    assert plan_service(kind, domain, value, None) is None


def test_a_number_written_as_text_is_not_parsed_because_it_would_skip_the_clamps() -> None:
    assert plan_service(K.SET_TEMPERATURE, "climate", "35", None) is None
    assert plan_service(K.SET_VOLUME, "media_player", "100", "%") is None


@pytest.mark.parametrize(
    ("said", "word"),
    [
        ("Heat", "heat"),
        (" fan only ", "fan_only"),
        ("fan-only", "fan_only"),
        ("Heat-Cool", "heat_cool"),
    ],
)
def test_a_climate_mode_is_sent_as_home_assistants_own_word(said: str, word: str) -> None:
    planned = plan_service(K.SET_HVAC_MODE, "climate", said, None)

    assert planned is not None
    assert planned.data == {"hvac_mode": word}


@pytest.mark.parametrize("unit", [None, "", " ", "%", "percent", "Percent", " pct "])
def test_a_percentage_may_be_given_with_any_spelling_of_percent_or_with_no_unit(
    unit: str | None,
) -> None:
    assert plan_service(K.SET_POSITION, "cover", 30, unit) is not None


@pytest.mark.parametrize("unit", ["°C", "\N{DEGREE CELSIUS}", "celsius", "°F", "F", "degrees"])
def test_a_set_point_may_name_a_temperature_unit_and_is_never_converted(unit: str) -> None:
    # Nobody told the table which scale the house uses, so a named scale is taken to be its own.
    planned = plan_service(K.SET_TEMPERATURE, "climate", 20, unit)

    assert planned is not None
    assert planned.data == {"temperature": 20.0}


@pytest.mark.parametrize(
    ("kind", "domain", "unit"),
    [
        (K.SET_TEMPERATURE, "climate", "%"),
        (K.SET_TEMPERATURE, "climate", "K"),
        (K.SET_BRIGHTNESS, "light", "lux"),
        (K.SET_VOLUME, "media_player", "dB"),
        (K.SET_POSITION, "cover", "°C"),
    ],
)
def test_a_unit_of_another_dimension_is_unsupported_rather_than_reinterpreted(
    kind: ActionKind, domain: str, unit: str
) -> None:
    assert plan_service(kind, domain, 20, unit) is None


@pytest.mark.parametrize(
    ("unit", "house_unit"),
    [("°F", "°C"), ("fahrenheit", "°C"), ("F", " °c "), ("°C", "°F"), ("celsius", "fahrenheit")],
)
def test_a_set_point_in_the_scale_the_house_does_not_use_is_refused_not_reinterpreted(
    unit: str, house_unit: str
) -> None:
    planned = plan_service(
        K.SET_TEMPERATURE, "climate", 70, unit, house_temperature_unit=house_unit
    )

    assert planned is None


@pytest.mark.parametrize(
    ("unit", "house_unit"),
    [
        ("°C", "°C"),
        ("celsius", "\N{DEGREE CELSIUS}"),
        ("°F", "°F"),
        ("degrees", "°C"),
        ("°", "°F"),
        (None, "°C"),
        ("", "°F"),
        ("degrees", "an unknown unit"),
    ],
)
def test_a_set_point_in_the_houses_own_scale_or_in_no_named_scale_is_planned(
    unit: str | None, house_unit: str
) -> None:
    planned = plan_service(
        K.SET_TEMPERATURE, "climate", 20, unit, house_temperature_unit=house_unit
    )

    assert planned is not None
    assert planned.data == {"temperature": 20.0}


@pytest.mark.parametrize("house_unit", ["K", "", "warm", "%"])
def test_a_house_unit_the_table_cannot_read_vouches_for_no_named_scale(house_unit: str) -> None:
    for unit in ("°C", "°F"):
        planned = plan_service(
            K.SET_TEMPERATURE, "climate", 20, unit, house_temperature_unit=house_unit
        )
        assert planned is None


def test_the_houses_temperature_unit_changes_nothing_but_set_points() -> None:
    assert plan_service(K.SET_VOLUME, "media_player", 40, "%", house_temperature_unit="°C")
    assert plan_service(K.SET_POSITION, "cover", 40, "°C", house_temperature_unit="°C") is None
    assert plan_service(K.SET_TEMPERATURE, "climate", 20, "%", house_temperature_unit="°C") is None


def test_a_value_sent_with_a_kind_that_takes_none_is_never_forwarded() -> None:
    planned = plan_service(K.TURN_ON, "light", 80, "%")

    assert planned == PlannedService(HouseService.LIGHT_TURN_ON, {})


def test_planned_data_is_read_only() -> None:
    planned = plan_service(K.SET_BRIGHTNESS, "light", 10, None)

    assert planned is not None
    with pytest.raises(TypeError):
        planned.data["brightness_pct"] = 100  # type: ignore[index]  # the point of the test


def test_a_service_that_grew_a_second_data_key_is_refused_rather_than_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widened = dict(SERVICE_DATA)
    widened[S.MEDIA_VOLUME_SET] = MappingProxyType(
        {"volume_level": DataField(0, 1), "announce": DataField(flag=True, required=False)}
    )
    monkeypatch.setattr(service_table, "SERVICE_DATA", widened)

    assert plan_service(K.SET_VOLUME, "media_player", 40, None) is None


def test_a_kind_that_cannot_supply_a_key_its_service_now_requires_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stricter = dict(SERVICE_DATA)
    stricter[S.LIGHT_TURN_OFF] = MappingProxyType({"transition": DataField(0, 10)})
    monkeypatch.setattr(service_table, "SERVICE_DATA", stricter)

    assert plan_service(K.TURN_OFF, "light", None, None) is None

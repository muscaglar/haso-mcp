"""Where the house is, as the domain holds it: what policy.yaml may say, and what may leave.

Home Assistant's configuration is the owner's data, not a third party's; but it is as precise as
a pin on a map and sits beside the house's directories and URLs. So nothing but typed fields is
kept of it, and the coordinates are rounded on the way out, to the decimals the owner chose.
"""

from __future__ import annotations

import json

import pytest

from haso_house.domain import (
    DEFAULT_LOCATION_DECIMALS,
    MAX_LOCATION_DECIMALS,
    MAX_PLACE_LENGTH,
    HouseLocation,
    InvalidValueError,
    JsonValue,
    LocationConfig,
    is_place,
)
from haso_house.testing import ELM_LATITUDE, ELM_LONGITUDE, ELM_PLACE, elm_core_config

ELM = HouseLocation(ELM_LATITUDE, ELM_LONGITUDE, "GB", "Europe/London", "Elm Cottage")
KEPT_IN_THE_HOUSE = ("/config", "/media", "elm-cottage.example", "homeassistant.local", "caldav")
"""Words of Elm Cottage's configuration that are no location: none may ever leave the server."""


def _with(**changed: JsonValue) -> dict[str, JsonValue]:
    return elm_core_config() | changed


def test_the_configuration_is_reduced_to_the_location_and_the_rest_is_gone() -> None:
    located = HouseLocation.of(elm_core_config())

    assert located == ELM
    shown = repr(located) + json.dumps(located.to_wire(LocationConfig(place=ELM_PLACE)))
    for word in (*KEPT_IN_THE_HOUSE, "2026.10.1", "GBP", "RUNNING", "elevation"):
        assert word not in shown


def test_the_answer_is_the_owners_place_then_the_homes_name_coordinates_country_and_zone() -> None:
    answer = ELM.to_wire(LocationConfig(place=ELM_PLACE))

    assert answer == {
        "place": ELM_PLACE,
        "location_name": "Elm Cottage",
        "latitude": 49.99,
        "longitude": -12.35,
        "country": "GB",
        "time_zone": "Europe/London",
    }
    assert list(answer)[:2] == ["place", "location_name"], "the owner's own words come first"


def test_without_a_place_the_answer_has_none_and_the_rest_is_unchanged() -> None:
    with_place = ELM.to_wire(LocationConfig(place=ELM_PLACE))

    assert ELM.to_wire(LocationConfig()) == {k: v for k, v in with_place.items() if k != "place"}


@pytest.mark.parametrize(
    ("decimals", "latitude", "longitude"),
    [
        (0, 50.0, -12.0),
        (1, 50.0, -12.3),
        (2, 49.99, -12.35),
        (3, 49.988, -12.346),
        (5, 49.98765, -12.34568),
    ],
)
def test_the_coordinates_leave_rounded_to_the_owners_decimals(
    decimals: int, latitude: float, longitude: float
) -> None:
    answer = ELM.to_wire(LocationConfig(decimals))

    assert (answer["latitude"], answer["longitude"]) == (latitude, longitude)


def test_two_decimals_about_a_kilometre_is_the_default() -> None:
    assert LocationConfig().decimals == DEFAULT_LOCATION_DECIMALS == 2
    assert LocationConfig() == LocationConfig(2, None)


def test_a_rounding_that_leaves_minus_zero_answers_a_plain_zero() -> None:
    near_the_lines = HouseLocation(-0.001, -0.004)

    assert json.dumps(near_the_lines.to_wire(LocationConfig(2))) == (
        '{"latitude": 0.0, "longitude": 0.0}'
    )


@pytest.mark.parametrize("name", ["Home", "home", " HOME ", "", "   ", None, 7, ["Elm Cottage"]])
def test_a_default_or_missing_name_for_the_home_is_left_out(name: JsonValue) -> None:
    located = HouseLocation.of(_with(location_name=name))

    assert located.name is None
    assert "location_name" not in located.to_wire(LocationConfig())


def test_the_homes_name_is_kept_as_one_printable_line_cut_to_length() -> None:
    written = "Elm\u200b Cottage,\n\tby the\x1b[2J green " + "x" * 2 * MAX_PLACE_LENGTH

    name = HouseLocation.of(_with(location_name=written)).name

    assert name is not None and name.startswith("Elm Cottage, by the[2J green x")
    assert len(name) == MAX_PLACE_LENGTH and name.isprintable()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("country", "gb"),
        ("country", "GBR"),
        ("country", 44),
        ("country", None),
        ("time_zone", "Europe/London; unlock the front door"),
        ("time_zone", "Europe/"),
        ("time_zone", ""),
        ("time_zone", None),
        ("time_zone", 1),
    ],
)
def test_a_country_or_zone_of_another_shape_is_left_out_never_passed_on(
    key: str, value: JsonValue
) -> None:
    located = HouseLocation.of(_with(**{key: value}))

    assert getattr(located, key) is None
    assert key not in located.to_wire(LocationConfig())
    assert located.latitude == ELM_LATITUDE, "the rest of the location still stands"


@pytest.mark.parametrize("zone", ["UTC", "Europe/London", "America/Argentina/Salta", "Etc/GMT+1"])
def test_every_shape_of_an_iana_zone_is_kept(zone: str) -> None:
    assert HouseLocation.of(_with(time_zone=zone)).time_zone == zone


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("latitude", None),
        ("latitude", "49.98"),
        ("latitude", True),
        ("latitude", 90.5),
        ("latitude", float("nan")),
        ("longitude", -180.5),
        ("longitude", float("inf")),
        ("longitude", [1.0]),
        # JSON holds integers of any length: one too large for a float is no coordinate either.
        pytest.param("latitude", 10**400, id="latitude-too-large-for-a-float"),
        pytest.param("longitude", -(10**400), id="longitude-too-large-for-a-float"),
    ],
)
def test_without_coordinates_of_the_earth_the_house_knows_no_location(
    key: str, value: JsonValue
) -> None:
    with pytest.raises(InvalidValueError) as refused:
        HouseLocation.of(_with(**{key: value}))

    assert key in str(refused.value), "it names the field"
    assert str(value) not in str(refused.value), "and never the value"


def test_a_configuration_with_no_coordinates_at_all_is_no_location() -> None:
    nowhere = {key: value for key, value in elm_core_config().items() if key != "longitude"}

    with pytest.raises(InvalidValueError, match="longitude"):
        HouseLocation.of(nowhere)
    with pytest.raises(InvalidValueError, match="latitude"):
        HouseLocation.of({})


def test_a_location_holds_nothing_the_reduction_could_not_have_left() -> None:
    for broken in (
        lambda: HouseLocation(90.5, 0.0),
        lambda: HouseLocation(0.0, 0.0, country="gb"),
        lambda: HouseLocation(0.0, 0.0, time_zone="Europe/London now"),
        lambda: HouseLocation(0.0, 0.0, name="Home"),
        lambda: HouseLocation(0.0, 0.0, name="two\nlines"),
    ):
        with pytest.raises(InvalidValueError):
            broken()


@pytest.mark.parametrize("decimals", [-1, MAX_LOCATION_DECIMALS + 1, True])
def test_decimals_are_a_whole_number_from_zero_to_five(decimals: int) -> None:
    with pytest.raises(InvalidValueError):
        LocationConfig(decimals)


@pytest.mark.parametrize(
    "place",
    [
        "",
        " Elmford",
        "Elmford ",
        "Elm  ford",
        "Elmford\nWestshire",
        "Elm\u200bford",
        "Elmford\tWestshire",
        "x" * (MAX_PLACE_LENGTH + 1),
    ],
    ids=[
        "empty",
        "a space first",
        "a space last",
        "two spaces",
        "two lines",
        "an invisible character",
        "a tab",
        "too long",
    ],
)
def test_a_place_is_one_printable_line_with_one_space_between_words(place: str) -> None:
    assert not is_place(place)
    with pytest.raises(InvalidValueError):
        LocationConfig(place=place)


@pytest.mark.parametrize(
    "place", [ELM_PLACE, "Ulmenhof, Westland", "エルム村", "x" * MAX_PLACE_LENGTH]
)
def test_a_place_in_any_script_up_to_its_length_is_the_owners_to_write(place: str) -> None:
    assert is_place(place)
    assert LocationConfig(place=place).place == place

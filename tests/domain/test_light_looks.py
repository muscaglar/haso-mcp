"""How a light should look: the colour words and numbers a look is made of, and what a light takes.

A look is ONE value with up to three parts. What a light takes of it is read from Home Assistant's
`supported_color_modes`, and a part a light cannot take is left out, never sent and never guessed.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    CLAMPED_BY,
    COLOR_NAMES,
    SERVICE_DATA,
    WARMTH,
    ActionKind,
    ActRequest,
    ClampKind,
    DataField,
    EntityId,
    ExplainedAction,
    HouseService,
    IdempotencyKey,
    InvalidValueError,
    LightLook,
    LookPart,
    ServiceCall,
    TargetSelector,
    args_digest,
    color_named,
    kelvin_named,
    parts_taken,
    rgb_of,
)

B, T, C = LookPart.BRIGHTNESS, LookPart.COLOR_TEMP, LookPart.COLOR
NONE = frozenset[LookPart]()
LOUNGE = TargetSelector(area="lounge")
KEY = IdempotencyKey("turn-1-call-1")
RED = (255, 0, 0)

# ------------------------------------------------------------------------------------------------
# Colours by name or by number, colour temperatures by number or by word.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "rgb"),
    [
        ("red", (255, 0, 0)),
        ("Red", (255, 0, 0)),
        ("Dark Orange", (255, 140, 0)),
        ("dark-orange", (255, 140, 0)),
        (" dark_orange ", (255, 140, 0)),
        ("DEEPSKYBLUE", (0, 191, 255)),
        ("#FF8C00", (255, 140, 0)),
        ("#ff8c00", (255, 140, 0)),
        (" #010203 ", (1, 2, 3)),
        ("grey", (128, 128, 128)),
        ("gray", (128, 128, 128)),
    ],
)
def test_a_colour_is_a_css_name_in_any_case_and_spacing_or_rrggbb(
    text: str, rgb: tuple[int, int, int]
) -> None:
    assert color_named(text) == rgb


@pytest.mark.parametrize(
    "text",
    ["black", "#000000", "sunset", "", "  ", "#12345", "#1234567", "#gggggg", "ff8c00", "red!"],
)
def test_anything_else_is_no_colour_and_black_is_none_a_light_can_show(text: str) -> None:
    assert color_named(text) is None


def test_the_colour_names_are_the_css_ones_without_black() -> None:
    # Home Assistant knows these names too; black would turn a light off, not colour it.
    assert len(COLOR_NAMES) == 147
    assert "black" not in COLOR_NAMES
    assert all(name.isalpha() and name == name.lower() for name in COLOR_NAMES)
    assert all(rgb_of(rgb) == rgb for rgb in COLOR_NAMES.values())


@pytest.mark.parametrize(("word", "kelvin"), [("warm", 2700), ("Neutral", 4000), (" COOL ", 6500)])
def test_a_colour_temperature_may_be_one_of_three_words(word: str, kelvin: int) -> None:
    assert kelvin_named(word) == kelvin
    assert kelvin in WARMTH.values()


@pytest.mark.parametrize("word", ["hot", "warm white", "daylight", "", "2700"])
def test_no_other_word_is_a_colour_temperature(word: str) -> None:
    assert kelvin_named(word) is None


@pytest.mark.parametrize(
    ("value", "rgb"),
    [
        ([255, 0, 0], RED),
        ((1, 2, 3), (1, 2, 3)),
        ([0, 0, 1], (0, 0, 1)),
        ([0, 0, 0], None),
        ([256, 0, 0], None),
        ([-1, 0, 0], None),
        ([255, 0], None),
        ([255, 0, 0, 0], None),
        ([255.0, 0, 0], None),
        ([True, 0, 0], None),
        ("#ff0000", None),
        ({"r": 255}, None),
        (None, None),
    ],
)
def test_a_colour_as_numbers_is_three_whole_numbers_from_0_to_255_and_not_black(
    value: Any, rgb: tuple[int, int, int] | None
) -> None:
    assert rgb_of(value) == rgb


# ------------------------------------------------------------------------------------------------
# A look: at least one part, finite numbers, a real colour; what one light is sent of it.
# ------------------------------------------------------------------------------------------------


def test_a_look_names_its_parts_and_writes_its_colour_as_rrggbb() -> None:
    look = LightLook(brightness=30, color_temp=2700.0, color=(255, 140, 0))

    assert look.parts == {B, T, C}
    assert look.as_arguments() == {"brightness": 30, "color_temp": 2700.0, "color": "#ff8c00"}
    assert LightLook(color=RED).as_arguments() == {"color": "#ff0000"}
    assert LightLook(brightness=0).parts == {B}
    assert hash(look) == hash(LightLook(30, 2700.0, (255, 140, 0)))


@pytest.mark.parametrize(
    "look",
    [
        {},
        {"brightness": math.nan},
        {"color_temp": math.inf},
        {"brightness": True},
        {"color": (0, 0, 0)},
        {"color": (255, 0)},
        {"color": (255.0, 0, 0)},
        {"color": "red"},
    ],
    ids=str,
)
def test_a_look_without_a_part_or_with_a_part_that_is_no_value_is_refused(
    look: dict[str, Any],
) -> None:
    with pytest.raises(InvalidValueError):
        LightLook(**look)


@pytest.mark.parametrize(
    ("asked", "takes", "sent", "left_out"),
    [
        pytest.param({B, T, C}, {B, T, C}, {B, C}, NONE, id="a colour light takes the colour"),
        pytest.param({B, T, C}, {B, T}, {B, T}, NONE, id="a white one takes the white"),
        pytest.param({B, T, C}, {B}, {B}, {T, C}, id="a dimmer takes neither"),
        pytest.param({B, T, C}, NONE, NONE, {B, T, C}, id="a switch takes nothing"),
        pytest.param({C}, {B, T}, NONE, {C}, id="a colour a white light cannot show"),
        pytest.param({T}, {B, T, C}, {T}, NONE, id="a white on a colour light"),
        pytest.param({B}, NONE, NONE, {B}, id="a brightness on a switch"),
        pytest.param({B, C}, {B, T, C}, {B, C}, NONE, id="all of it"),
    ],
)
def test_a_light_is_sent_what_it_takes_and_told_what_it_could_not(
    asked: set[LookPart], takes: set[LookPart], sent: set[LookPart], left_out: set[LookPart]
) -> None:
    values: dict[str, Any] = {
        "brightness": 30.0 if B in asked else None,
        "color_temp": 2700.0 if T in asked else None,
        "color": RED if C in asked else None,
    }

    assert LightLook(**values).sent_and_left_out(takes) == (sent, left_out)


@pytest.mark.parametrize(
    ("modes", "takes"),
    [
        pytest.param(["onoff"], NONE, id="a switch"),
        pytest.param(["brightness"], {B}, id="a dimmer"),
        pytest.param(["white"], {B}, id="a white channel"),
        pytest.param(["color_temp"], {B, T}, id="a white that warms and cools"),
        pytest.param(["hs"], {B, T, C}, id="colour: Home Assistant shows a white as a colour"),
        pytest.param(["color_temp", "xy"], {B, T, C}, id="colour and white"),
        pytest.param(["rgbww"], {B, T, C}, id="rgbww"),
        pytest.param(["rgb", "onoff"], {B, T, C}, id="rgb"),
        pytest.param([], NONE, id="no mode at all"),
        pytest.param(["unknown", 7], NONE, id="no mode it knows"),
        pytest.param(None, {B}, id="no attribute: the brightness, as set_brightness sends it"),
        pytest.param("color_temp", {B}, id="a text, not a list"),
        pytest.param({"color_temp": True}, {B}, id="an object, not a list"),
    ],
)
def test_what_a_light_takes_is_read_from_its_colour_modes(modes: Any, takes: set[LookPart]) -> None:
    assert parts_taken(modes) == takes


# ------------------------------------------------------------------------------------------------
# A look rides `set_light` and nothing else; a digest of an older call does not move.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "value", "unit", "look"),
    [
        pytest.param(ActionKind.SET_LIGHT, None, None, None, id="set_light without a look"),
        pytest.param(ActionKind.SET_LIGHT, 30, None, LightLook(color=RED), id="and a value"),
        pytest.param(ActionKind.SET_LIGHT, None, "%", LightLook(color=RED), id="and a unit"),
        pytest.param(ActionKind.TURN_ON, None, None, LightLook(color=RED), id="a look elsewhere"),
    ],
)
def test_a_look_goes_with_set_light_only_and_set_light_with_nothing_else(
    kind: ActionKind, value: float | None, unit: str | None, look: LightLook | None
) -> None:
    with pytest.raises(InvalidValueError):
        ActRequest(kind, LOUNGE, KEY, value, unit, look=look)
    with pytest.raises(InvalidValueError):
        ExplainedAction(kind, LOUNGE, value, unit, look)


def test_the_digest_of_a_call_without_a_look_is_what_it_always_was() -> None:
    request = ActRequest(ActionKind.SET_BRIGHTNESS, LOUNGE, KEY, value=40, unit="%")

    assert request.digest == args_digest(
        {"action": "set_brightness", "targets": {"area": "lounge"}, "value": 40, "unit": "%"}
    )


def test_the_digest_of_a_look_is_its_canonical_arguments_and_tells_two_looks_apart() -> None:
    red = ActRequest(ActionKind.SET_LIGHT, LOUNGE, KEY, look=LightLook(color=RED))
    named = ActRequest(ActionKind.SET_LIGHT, LOUNGE, KEY, look=LightLook(color=(255, 0, 0)))
    blue = ActRequest(ActionKind.SET_LIGHT, LOUNGE, KEY, look=LightLook(color=(0, 0, 255)))

    assert red.digest == named.digest != blue.digest
    assert red.digest == args_digest(
        {
            "action": "set_light",
            "targets": {"area": "lounge"},
            "value": None,
            "unit": None,
            "light": {"color": "#ff0000"},
        }
    )


def test_every_action_that_takes_one_number_has_the_clamp_of_the_same_word() -> None:
    assert {kind.value for kind in CLAMPED_BY} == {kind.value for kind in CLAMPED_BY.values()}
    assert set(CLAMPED_BY.values()) == set(ClampKind) - {ClampKind.SET_COLOR_TEMP}
    assert ActionKind.SET_LIGHT not in CLAMPED_BY  # bounded part by part
    assert ClampKind.SET_COLOR_TEMP.value not in {kind.value for kind in ActionKind}


# ------------------------------------------------------------------------------------------------
# The colour field of the frozen table: three whole numbers, frozen once checked.
# ------------------------------------------------------------------------------------------------

COLOUR_FIELD = SERVICE_DATA[HouseService.LIGHT_TURN_ON]["rgb_color"]


def test_the_light_fields_of_the_frozen_table_are_brightness_white_and_colour() -> None:
    assert dict(SERVICE_DATA[HouseService.LIGHT_TURN_ON]) == {
        "brightness_pct": DataField(0, 100, required=False),
        "color_temp_kelvin": DataField(1000, 10000, required=False),
        "rgb_color": DataField(0, 255, required=False, size=3),
    }


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ([255, 140, 0], True),
        ((0, 0, 0), True),  # the table bounds the numbers; black is refused before it
        ([255, 140], False),
        ([255, 140, 0, 0], False),
        ([256, 0, 0], False),
        ([1.5, 0, 0], False),
        ([True, 0, 0], False),
        ("255,140,0", False),
        (255, False),
        (None, False),
    ],
)
def test_a_colour_datum_is_three_whole_numbers_inside_the_range(value: Any, accepted: bool) -> None:
    assert COLOUR_FIELD.accepts(value) is accepted


def test_a_colour_in_a_call_is_frozen_so_what_policy_checked_cannot_change() -> None:
    data: dict[str, Any] = {"rgb_color": [255, 0, 0]}
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId("light.lounge_lamp"),), data)
    data["rgb_color"].append(7)

    assert call.data["rgb_color"] == (255, 0, 0)
    assert call.for_entity(EntityId("light.lounge_lamp")).data == call.data


@settings(derandomize=True, database=None, deadline=None, max_examples=300)
@given(
    brightness=st.none() | st.floats(allow_nan=True, allow_infinity=True),
    kelvin=st.none() | st.floats(allow_nan=True, allow_infinity=True),
    color=st.none() | st.tuples(*[st.integers(-5, 260)] * 3),
)
def test_a_look_either_is_whole_or_refuses_to_exist(
    brightness: float | None, kelvin: float | None, color: tuple[int, int, int] | None
) -> None:
    try:
        look = LightLook(brightness, kelvin, color)
    except InvalidValueError:
        return
    assert look.parts
    assert all(math.isfinite(n) for n in (brightness, kelvin) if n is not None)
    assert color is None or rgb_of(color) == color

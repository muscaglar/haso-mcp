"""How a light should look: its brightness, a white of some colour temperature, or a colour.

`act` carries ONE `LightLook` with the action `set_light`, so that a mood of several lights is a
few calls and not one per number. A colour is a name of a closed list (the CSS colour names, which
Home Assistant knows too) or `#rrggbb`; a colour temperature is kelvin, or one of three words.
What a light can take of a look is read from its `supported_color_modes`: no light is sent what it
cannot show, and the answer says what it could not. Pure: no I/O.
"""

from __future__ import annotations

import math
import re
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import JsonValue

type Rgb = tuple[int, int, int]
"""A colour as red, green and blue, each a whole number from 0 to 255."""


class LookPart(StrEnum):
    """One part of a look, by its field in the `light` object of `act`."""

    BRIGHTNESS = "brightness"
    """Percent, 0 to 100."""

    COLOR_TEMP = "color_temp"
    """A white of this colour temperature, in kelvin."""

    COLOR = "color"
    """A colour."""


SHADES = frozenset({LookPart.COLOR, LookPart.COLOR_TEMP})
"""The two parts that say what colour the light is. Home Assistant takes one of them per call."""

WARMTH: Mapping[str, int] = MappingProxyType({"warm": 2700, "neutral": 4000, "cool": 6500})
"""The words a colour temperature may be given in, and the kelvin each one stands for."""

_CSS_COLORS: Mapping[str, str] = {
    "aliceblue": "f0f8ff", "antiquewhite": "faebd7", "aqua": "00ffff", "aquamarine": "7fffd4",
    "azure": "f0ffff", "beige": "f5f5dc", "bisque": "ffe4c4", "blanchedalmond": "ffebcd",
    "blue": "0000ff", "blueviolet": "8a2be2", "brown": "a52a2a", "burlywood": "deb887",
    "cadetblue": "5f9ea0", "chartreuse": "7fff00", "chocolate": "d2691e", "coral": "ff7f50",
    "cornflowerblue": "6495ed", "cornsilk": "fff8dc", "crimson": "dc143c", "cyan": "00ffff",
    "darkblue": "00008b", "darkcyan": "008b8b", "darkgoldenrod": "b8860b", "darkgray": "a9a9a9",
    "darkgreen": "006400", "darkgrey": "a9a9a9", "darkkhaki": "bdb76b", "darkmagenta": "8b008b",
    "darkolivegreen": "556b2f", "darkorange": "ff8c00", "darkorchid": "9932cc",
    "darkred": "8b0000", "darksalmon": "e9967a", "darkseagreen": "8fbc8f",
    "darkslateblue": "483d8b", "darkslategray": "2f4f4f", "darkslategrey": "2f4f4f",
    "darkturquoise": "00ced1", "darkviolet": "9400d3", "deeppink": "ff1493",
    "deepskyblue": "00bfff", "dimgray": "696969", "dimgrey": "696969", "dodgerblue": "1e90ff",
    "firebrick": "b22222", "floralwhite": "fffaf0", "forestgreen": "228b22", "fuchsia": "ff00ff",
    "gainsboro": "dcdcdc", "ghostwhite": "f8f8ff", "gold": "ffd700", "goldenrod": "daa520",
    "gray": "808080", "green": "008000", "greenyellow": "adff2f", "grey": "808080",
    "honeydew": "f0fff0", "hotpink": "ff69b4", "indianred": "cd5c5c", "indigo": "4b0082",
    "ivory": "fffff0", "khaki": "f0e68c", "lavender": "e6e6fa", "lavenderblush": "fff0f5",
    "lawngreen": "7cfc00", "lemonchiffon": "fffacd", "lightblue": "add8e6",
    "lightcoral": "f08080", "lightcyan": "e0ffff", "lightgoldenrodyellow": "fafad2",
    "lightgray": "d3d3d3", "lightgreen": "90ee90", "lightgrey": "d3d3d3", "lightpink": "ffb6c1",
    "lightsalmon": "ffa07a", "lightseagreen": "20b2aa", "lightskyblue": "87cefa",
    "lightslategray": "778899", "lightslategrey": "778899", "lightsteelblue": "b0c4de",
    "lightyellow": "ffffe0", "lime": "00ff00", "limegreen": "32cd32", "linen": "faf0e6",
    "magenta": "ff00ff", "maroon": "800000", "mediumaquamarine": "66cdaa", "mediumblue": "0000cd",
    "mediumorchid": "ba55d3", "mediumpurple": "9370db", "mediumseagreen": "3cb371",
    "mediumslateblue": "7b68ee", "mediumspringgreen": "00fa9a", "mediumturquoise": "48d1cc",
    "mediumvioletred": "c71585", "midnightblue": "191970", "mintcream": "f5fffa",
    "mistyrose": "ffe4e1", "moccasin": "ffe4b5", "navajowhite": "ffdead", "navy": "000080",
    "oldlace": "fdf5e6", "olive": "808000", "olivedrab": "6b8e23", "orange": "ffa500",
    "orangered": "ff4500", "orchid": "da70d6", "palegoldenrod": "eee8aa", "palegreen": "98fb98",
    "paleturquoise": "afeeee", "palevioletred": "db7093", "papayawhip": "ffefd5",
    "peachpuff": "ffdab9", "peru": "cd853f", "pink": "ffc0cb", "plum": "dda0dd",
    "powderblue": "b0e0e6", "purple": "800080", "rebeccapurple": "663399", "red": "ff0000",
    "rosybrown": "bc8f8f", "royalblue": "4169e1", "saddlebrown": "8b4513", "salmon": "fa8072",
    "sandybrown": "f4a460", "seagreen": "2e8b57", "seashell": "fff5ee", "sienna": "a0522d",
    "silver": "c0c0c0", "skyblue": "87ceeb", "slateblue": "6a5acd", "slategray": "708090",
    "slategrey": "708090", "snow": "fffafa", "springgreen": "00ff7f", "steelblue": "4682b4",
    "tan": "d2b48c", "teal": "008080", "thistle": "d8bfd8", "tomato": "ff6347",
    "turquoise": "40e0d0", "violet": "ee82ee", "wheat": "f5deb3", "white": "ffffff",
    "whitesmoke": "f5f5f5", "yellow": "ffff00", "yellowgreen": "9acd32",
}  # fmt: skip


def _hex_rgb(digits: str) -> Rgb:
    return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))


COLOR_NAMES: Mapping[str, Rgb] = MappingProxyType(
    {name: _hex_rgb(digits) for name, digits in _CSS_COLORS.items()}
)
"""The colour names a look may be given in: CSS's, which Home Assistant knows as well.

Black is not among them: a light cannot show it, and Home Assistant would read it as "off".
"""

COLOR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
"""Home Assistant's colour modes in which a light shows a colour."""

_DIMMABLE = COLOR_MODES | {"brightness", "color_temp", "white"}
"""The colour modes in which a light takes a brightness: all but `onoff`."""

_HEX = re.compile(r"#([0-9a-fA-F]{6})")
_GAPS = re.compile(r"[\s_-]+")
_CHANNELS = 3
_LARGEST = 255


def lit_percent(level: float) -> float:
    """A LIT light's `brightness` (0 to 255) in whole percent: at least 1.

    0 % is off to Home Assistant, so a night light at its lowest level must never be read as 0.
    """
    return float(max(1, round(level * 100 / _LARGEST)))


def rgb_of(value: object) -> Rgb | None:
    """`value` as a colour: three whole numbers from 0 to 255, not all of them 0; None otherwise.

    Reads what a client wrote and what Home Assistant reports (`rgb_color`) alike.
    """
    if not isinstance(value, Sequence) or isinstance(value, str):
        return None
    channels = cast("Sequence[object]", value)
    if len(channels) != _CHANNELS:
        return None
    levels = [c for c in channels if isinstance(c, int) and not isinstance(c, bool)]
    if len(levels) != _CHANNELS or not all(0 <= c <= _LARGEST for c in levels) or not any(levels):
        return None
    red, green, blue = levels
    return (red, green, blue)


def color_named(text: str) -> Rgb | None:
    """The colour `text` names: a CSS colour name, in any case and spacing, or `#rrggbb`.

    "Dark Orange", "dark-orange" and "darkorange" are one name. None for anything else, black
    (`black`, `#000000`) included.
    """
    written = _HEX.fullmatch(text.strip())
    if written is not None:
        return rgb_of(_hex_rgb(written[1]))
    return COLOR_NAMES.get(_GAPS.sub("", text).casefold())


def kelvin_named(word: str) -> int | None:
    """The colour temperature a word of `WARMTH` stands for, in any case; None for any other."""
    return WARMTH.get(word.strip().casefold())


def _finite(value: object) -> bool:
    """Whether `value` is absent or a finite number; a flag or a text is neither."""
    if value is None:
        return True
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True, slots=True)
class LightLook:
    """What `set_light` asks a light to look like: at least one part.

    `brightness` is a percentage and `color_temp` kelvin. Both are held to their ranges only when
    the look is planned, after the owner's clamps have brought them inside, as every number is.
    Given BOTH a colour and a colour temperature, a light that shows colours takes the colour and
    one that can only change its white takes the colour temperature (`sent_and_left_out`).

    Raises:
        InvalidValueError: No part, a number that is not finite, or a colour that is not three
            whole numbers 0 to 255 (black included: a light shows none).
    """

    brightness: float | None = None
    color_temp: float | None = None
    color: Rgb | None = None

    def __post_init__(self) -> None:
        if self.brightness is None and self.color_temp is None and self.color is None:
            raise InvalidValueError("a look needs a brightness, a colour temperature or a colour")
        if not (_finite(self.brightness) and _finite(self.color_temp)):
            raise InvalidValueError("a look's brightness and colour temperature are numbers")
        if self.color is not None and rgb_of(self.color) != self.color:
            raise InvalidValueError("a look's colour is three whole numbers 0 to 255, not black")

    @property
    def parts(self) -> frozenset[LookPart]:
        """The parts this look gives."""
        given = (
            (LookPart.BRIGHTNESS, self.brightness),
            (LookPart.COLOR_TEMP, self.color_temp),
            (LookPart.COLOR, self.color),
        )
        return frozenset(part for part, value in given if value is not None)

    def sent_and_left_out(
        self, takes: Container[LookPart]
    ) -> tuple[frozenset[LookPart], frozenset[LookPart]]:
        """The parts a light that `takes` these is sent, and the parts it could not take.

        A colour wins over a colour temperature where a light takes both. Given both, a light that
        takes either leaves neither out: the other was only ever meant for other lights.
        """
        asked = self.parts
        sent = {part for part in asked if part in takes}
        if LookPart.COLOR in sent:
            sent.discard(LookPart.COLOR_TEMP)
        left_out = asked - sent - (SHADES if sent & SHADES else frozenset())
        return frozenset(sent), left_out

    def as_arguments(self) -> dict[str, JsonValue]:
        """The look as canonical tool arguments: the colour as `#rrggbb`, absent parts left out."""
        written: dict[str, JsonValue] = {}
        if self.brightness is not None:
            written[LookPart.BRIGHTNESS.value] = self.brightness
        if self.color_temp is not None:
            written[LookPart.COLOR_TEMP.value] = self.color_temp
        if self.color is not None:
            red, green, blue = self.color
            written[LookPart.COLOR.value] = f"#{red:02x}{green:02x}{blue:02x}"
        return written


def parts_taken(modes: JsonValue) -> frozenset[LookPart]:
    """Which parts of a look a light can take, by its `supported_color_modes` state attribute.

    A brightness in any mode but `onoff`. A colour temperature in `color_temp`, or in a colour mode,
    where Home Assistant shows it as the nearest colour. A colour in a colour mode only: given to a
    light that can only change its white, Home Assistant would turn it into a colour temperature
    that no clamp bounded. Modes that cannot be read (no state, no such attribute): the brightness
    alone, which `set_brightness` sends to any light as well.
    """
    if not isinstance(modes, Sequence) or isinstance(modes, str):
        return frozenset({LookPart.BRIGHTNESS})
    named = frozenset(mode for mode in modes if isinstance(mode, str))
    taken: set[LookPart] = set()
    if named & _DIMMABLE:
        taken.add(LookPart.BRIGHTNESS)
    if named & COLOR_MODES:
        taken |= SHADES
    elif "color_temp" in named:
        taken.add(LookPart.COLOR_TEMP)
    return frozenset(taken)

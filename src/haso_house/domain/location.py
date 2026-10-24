"""Where the house is: what policy.yaml lets out, and the ONLY shape the location takes here.

Home Assistant's core configuration says where the house stands, as precisely as its owner set it
on a map. That is the owner's own data, not a third party's, so reading it never taints a
session. It is precise, though, so the coordinates leave the server rounded to the decimals the
owner chose, and nothing else of the configuration exists here: two numbers, a country code, a
time zone's name and two lines of the owner's own words. No path, address, URL or component list
has a field to travel in.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.household import printable_line
from haso_house.domain.ids import JsonValue

DEFAULT_LOCATION_DECIMALS = 2
"""Two decimals of a degree: about a kilometre, which is as near as a local question needs."""

MAX_LOCATION_DECIMALS = 5
"""Five decimals is about a metre: no question about the area needs more, and the house less."""

MAX_PLACE_LENGTH = 100

DEFAULT_LOCATION_NAMES = frozenset({"home"})
"""What Home Assistant names a home nobody named (`Home`), compared case-folded: it says nothing."""

_LATITUDE = 90.0
_LONGITUDE = 180.0
_COUNTRY = re.compile(r"[A-Z]{2}")
"""ISO 3166-1 alpha-2, as Home Assistant stores a country."""
_TIME_ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{0,31}(?:/[A-Za-z0-9_+-]{1,32}){0,2}")
"""The shape of an IANA name (`UTC`, `Europe/London`, `America/Argentina/Salta`): no space, so
no sentence."""


def is_place(text: str) -> bool:
    """Whether `text` may be policy.yaml's `location.place`: the owner's words for where it is.

    ONE printable line of 1 to `MAX_PLACE_LENGTH` characters, as `printable_line` leaves one: no
    line break, control or format character, and single spaces between words, none at either end.
    """
    return 0 < len(text) <= MAX_PLACE_LENGTH and printable_line(text) == text


@dataclass(frozen=True, slots=True)
class LocationConfig:
    """policy.yaml's `location` key: how finely the coordinates leave, and the owner's words.

    Raises:
        InvalidValueError: `decimals` outside 0 to `MAX_LOCATION_DECIMALS`, or a `place` that
            `is_place` refuses.
    """

    decimals: int = DEFAULT_LOCATION_DECIMALS
    place: str | None = None

    def __post_init__(self) -> None:
        # `True` is an int to Python and would round to one decimal: it is no number of decimals.
        if isinstance(self.decimals, bool) or not 0 <= self.decimals <= MAX_LOCATION_DECIMALS:
            raise InvalidValueError(f"decimals is a whole number 0 to {MAX_LOCATION_DECIMALS}")
        if self.place is not None and not is_place(self.place):
            raise InvalidValueError("a place is one printable line of limited length")


def _degrees(config: Mapping[str, object], key: str, most: float) -> float:
    value = config.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidValueError(f"the configuration holds no {key}")
    # Bounded BEFORE anything makes a float of it: NaN and the infinities fail the comparison, and
    # so does an integer too large for a float, which `float` would answer with OverflowError.
    if not -most <= value <= most:
        raise InvalidValueError(f"the {key} is not one of the Earth")
    return float(value)


def _shaped(config: Mapping[str, object], key: str, shape: re.Pattern[str]) -> str | None:
    value = config.get(key)
    return value if isinstance(value, str) and shape.fullmatch(value) else None


def _named(value: object) -> str | None:
    """The owner's name for the home as one cut printable line; None for none or the default."""
    if not isinstance(value, str):
        return None
    name = printable_line(value)[:MAX_PLACE_LENGTH].strip()
    return name if name and name.casefold() not in DEFAULT_LOCATION_NAMES else None


@dataclass(frozen=True, slots=True)
class HouseLocation:
    """Where the house is, as Home Assistant's core configuration says, in typed fields only.

    The coordinates are held as Home Assistant has them and rounded only on the way out
    (`to_wire`). `name` is the configuration's `location_name`, None when it is the default.

    Raises:
        InvalidValueError: Coordinates that are not of the Earth, a country that is no code, a
            time zone of another shape, or a name that is not one cut printable line.
    """

    latitude: float
    longitude: float
    country: str | None = None
    time_zone: str | None = None
    name: str | None = None

    def __post_init__(self) -> None:
        coordinates = {"latitude": self.latitude, "longitude": self.longitude}
        _degrees(coordinates, "latitude", _LATITUDE)
        _degrees(coordinates, "longitude", _LONGITUDE)
        if self.country is not None and not _COUNTRY.fullmatch(self.country):
            raise InvalidValueError("a country is a code of two capital letters")
        if self.time_zone is not None and not _TIME_ZONE.fullmatch(self.time_zone):
            raise InvalidValueError("a time zone is an IANA name")
        if self.name is not None and _named(self.name) != self.name:
            raise InvalidValueError("a name is one printable line of limited length")

    @classmethod
    def of(cls, config: Mapping[str, object]) -> HouseLocation:
        """Reduce Home Assistant's core configuration to the location; the rest is dropped HERE.

        A country, time zone or name that is missing or of another shape is left out. Only the
        coordinates are required: without them the house knows no location.

        Raises:
            InvalidValueError: A latitude or longitude that is missing, not a number or not of
                the Earth. The message names the field and never its value.
        """
        return cls(
            _degrees(config, "latitude", _LATITUDE),
            _degrees(config, "longitude", _LONGITUDE),
            _shaped(config, "country", _COUNTRY),
            _shaped(config, "time_zone", _TIME_ZONE),
            _named(config.get("location_name")),
        )

    def to_wire(self, config: LocationConfig) -> dict[str, JsonValue]:
        """The object a client receives, coordinates rounded to `config.decimals`.

        The owner's `place` comes first when there is one, then the name Home Assistant gives the
        home when it is not the default; a field that is unknown is left out.
        """
        answer: dict[str, JsonValue] = {}
        if config.place is not None:
            answer["place"] = config.place
        if self.name is not None:
            answer["location_name"] = self.name
        # `+ 0.0` turns a -0.0 that rounding leaves (-0.001 to two decimals) into a plain 0.0.
        answer["latitude"] = round(self.latitude, config.decimals) + 0.0
        answer["longitude"] = round(self.longitude, config.decimals) + 0.0
        if self.country is not None:
            answer["country"] = self.country
        if self.time_zone is not None:
            answer["time_zone"] = self.time_zone
        return answer

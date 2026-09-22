"""The weather read: what may be asked, and the ONLY shape a provider's data can take here.

A weather integration's forecast is third-party JSON. Nothing of it is passed on as it came: a
value either fits one of the typed fields below (a condition of the fixed vocabulary, a number
inside its range, a time this server wrote itself) or it does not exist. There is no text field,
so no sentence of a provider can reach a client's language model.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain.entities import EntityRef, EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import JsonValue

WEATHER_DOMAIN = "weather"
"""The only domain the policy's weather reference, and a forecast request, may have."""

WEATHER_CONDITIONS = frozenset(
    {
        "clear-night", "cloudy", "fog", "hail", "lightning", "lightning-rainy", "partlycloudy",
        "pouring", "rainy", "snowy", "snowy-rainy", "sunny", "windy", "windy-variant",
        "exceptional",
    }
)  # fmt: skip
"""Home Assistant's fixed vocabulary of weather conditions. Whatever else arrives is `unknown`."""

UNKNOWN_CONDITION = "unknown"

MAX_HOURLY_FORECASTS = 24
MAX_DAILY_FORECASTS = 7

_ROWS_READ_PER_ENTRY = 4
"""How much of an over-long forecast is looked at: four rows for every entry that may leave."""
_MAX_TIME_LENGTH = 40
_UNITS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "temperature_unit": frozenset({"°C", "°F"}),
        "wind_speed_unit": frozenset({"km/h", "mph", "m/s", "kn", "ft/s"}),
        "precipitation_unit": frozenset({"mm", "in"}),
    }
)
"""The units Home Assistant itself writes for a weather entity; any other text is left out."""

_NOTHING: Mapping[str, object] = MappingProxyType({})
"""What a row that is no object holds: no time, so it is dropped."""

_TEMPERATURE = (-150.0, 150.0)
_PERCENT = (0.0, 100.0)
_WIND_SPEED = (0.0, 500.0)
_PRECIPITATION = (0.0, 2000.0)


class WeatherWhen(StrEnum):
    """The closed set of things the `weather` tool can be asked; the wire value of `when`."""

    NOW = "now"
    TODAY = "today"
    TOMORROW = "tomorrow"
    WEEK = "week"


class ForecastKind(StrEnum):
    """Which of Home Assistant's forecasts is read; the wire value of the service's `type`."""

    HOURLY = "hourly"
    DAILY = "daily"

    @property
    def most(self) -> int:
        """The most entries of this kind one answer holds."""
        return MAX_HOURLY_FORECASTS if self is ForecastKind.HOURLY else MAX_DAILY_FORECASTS


@dataclass(frozen=True, slots=True)
class WeatherRequest:
    """The arguments of the `weather` tool: the period, and nothing a caller could aim with."""

    when: WeatherWhen


@dataclass(frozen=True, slots=True)
class WeatherConfig:
    """policy.yaml's `weather` key: the ONE entity the tool reads, and the zone its days are of.

    Raises:
        InvalidValueError: The reference is not of the `weather` domain.
    """

    entity: EntityRef
    timezone: str = "UTC"

    def __post_init__(self) -> None:
        if self.entity.domain != WEATHER_DOMAIN:
            raise InvalidValueError(f"the weather entity is an entity of domain {WEATHER_DOMAIN}")


def _condition(value: object) -> str:
    return value if isinstance(value, str) and value in WEATHER_CONDITIONS else UNKNOWN_CONDITION


def _number(
    source: Mapping[str, object], key: str, bounds: tuple[float, float], digits: int = 1
) -> float | None:
    """The finite number under `key` inside `bounds`, rounded; None for anything else at all."""
    value = source.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return round(float(value), digits) if bounds[0] <= value <= bounds[1] else None


def _whole(source: Mapping[str, object], key: str) -> int | None:
    number = _number(source, key, _PERCENT, digits=0)
    return None if number is None else int(number)


def _utc(value: object) -> datetime | None:
    """A time WITH an offset, in UTC; None for whatever is not one (a provider's text included)."""
    if not isinstance(value, str) or len(value) > _MAX_TIME_LENGTH:
        return None
    try:
        moment = datetime.fromisoformat(value)
        return None if moment.tzinfo is None else moment.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _checked(condition: str, *moments: datetime) -> None:
    if condition != UNKNOWN_CONDITION and condition not in WEATHER_CONDITIONS:
        raise InvalidValueError("a weather condition is one of the fixed vocabulary, or unknown")
    if any(moment.utcoffset() is None for moment in moments):
        raise InvalidValueError("a forecast time carries its offset")


def _present(fields: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    return {name: value for name, value in fields.items() if value is not None}


@dataclass(frozen=True, slots=True)
class WeatherNow:
    """The current weather: the entity's state and three checked numbers of its attributes.

    Raises:
        InvalidValueError: A condition outside the vocabulary (build one with `of`).
    """

    condition: str
    temperature: float | None = None
    humidity: int | None = None
    wind_speed: float | None = None

    def __post_init__(self) -> None:
        _checked(self.condition)

    @classmethod
    def of(cls, state: EntityState) -> WeatherNow:
        """Reduce a weather entity's state to typed fields; its other attributes are dropped."""
        held = state.attributes
        return cls(
            _condition(state.state),
            _number(held, "temperature", _TEMPERATURE),
            _whole(held, "humidity"),
            _number(held, "wind_speed", _WIND_SPEED),
        )

    def to_wire(self) -> dict[str, JsonValue]:
        """The object a client receives; a field that could not be read is left out."""
        return _present(
            {
                "condition": self.condition,
                "temperature": self.temperature,
                "humidity": self.humidity,
                "wind_speed": self.wind_speed,
            }
        )


@dataclass(frozen=True, slots=True)
class WeatherUnits:
    """The units Home Assistant reports for the entity, each one of a fixed set or absent."""

    temperature: str | None = None
    wind_speed: str | None = None
    precipitation: str | None = None

    @classmethod
    def of(cls, state: EntityState) -> WeatherUnits:
        """Read the three unit attributes; a text that is no known unit is left out."""
        found = (state.attributes.get(name) for name in _UNITS)
        known = (
            value if isinstance(value, str) and value in allowed else None
            for value, allowed in zip(found, _UNITS.values(), strict=True)
        )
        return cls(*known)

    def to_wire(self) -> dict[str, JsonValue]:
        """The object a client receives; an unknown unit is left out."""
        return _present(
            {
                "temperature": self.temperature,
                "wind_speed": self.wind_speed,
                "precipitation": self.precipitation,
            }
        )


@dataclass(frozen=True, slots=True)
class ForecastEntry:
    """One hour or one day of a forecast. `temperature` is a day's HIGH, `low` exists for days.

    Raises:
        InvalidValueError: A condition outside the vocabulary, or a time without an offset.
    """

    at: datetime
    condition: str
    temperature: float | None = None
    low: float | None = None
    precipitation: float | None = None
    precipitation_probability: int | None = None
    wind_speed: float | None = None

    def __post_init__(self) -> None:
        _checked(self.condition, self.at)

    def to_wire(self, kind: ForecastKind) -> dict[str, JsonValue]:
        """The object a client receives: a day has `high` and `low`, an hour `temperature`."""
        daily = kind is ForecastKind.DAILY
        return _present(
            {
                "time": self.at.astimezone(UTC).isoformat(),
                "condition": self.condition,
                "high" if daily else "temperature": self.temperature,
                "low": self.low if daily else None,
                "precipitation": self.precipitation,
                "precipitation_probability": self.precipitation_probability,
                "wind_speed": self.wind_speed,
            }
        )


def typed_forecast(rows: object, kind: ForecastKind) -> tuple[ForecastEntry, ...]:
    """Reduce the rows a provider sent to typed entries, earliest first, cut to the kind's cap.

    Never raises: what is no list holds no forecast, a row that is no object or has no readable
    time is dropped, and of an over-long list only the beginning is looked at.
    """
    if isinstance(rows, str) or not isinstance(rows, Sequence):
        return ()
    entries: list[ForecastEntry] = []
    for row in cast("Sequence[object]", rows)[: kind.most * _ROWS_READ_PER_ENTRY]:
        held = cast("Mapping[str, object]", row) if isinstance(row, Mapping) else _NOTHING
        at = _utc(held.get("datetime"))
        if at is not None:
            entries.append(
                ForecastEntry(
                    at,
                    _condition(held.get("condition")),
                    _number(held, "temperature", _TEMPERATURE),
                    _number(held, "templow", _TEMPERATURE),
                    _number(held, "precipitation", _PRECIPITATION),
                    _whole(held, "precipitation_probability"),
                    _number(held, "wind_speed", _WIND_SPEED),
                )
            )
    return tuple(sorted(entries, key=lambda entry: entry.at)[: kind.most])

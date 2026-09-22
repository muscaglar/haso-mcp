"""Elm Cottage's weather, and a `WeatherReader` that answers from it.

The entity stands in NO area, as Home Assistant's own does, so no scope covers it and no tool but
`weather` reads it. The forecast is RAW, as a provider sends it: with fields this project has never
seen, an attribution, and numbers that are not rounded. Times run from the clock's own morning.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from haso_house.domain import (
    EntityId,
    EntityRef,
    ForecastEntry,
    ForecastKind,
    JsonValue,
    WeatherConfig,
    typed_forecast,
)
from haso_house.ports import Clock
from haso_house.testing.builders import make_entity
from haso_house.testing.fake_house import FakeHouse

WEATHER_HOME = EntityRef("weather", "met", "elm-home")
WEATHER_ENTITY = EntityId("weather.home")
ELM_WEATHER = WeatherConfig(WEATHER_HOME, timezone="Europe/London")
"""policy.yaml's `weather` key for Elm Cottage."""

_ATTRIBUTION = "Weather forecast from a provider, delivered by an institute."
_SKIES = ("cloudy", "rainy", "partlycloudy", "sunny", "pouring", "fog", "windy", "clear-night")


class HouseWeather:
    """A `WeatherReader` over a `FakeHouse`: one entity's RAW forecast, reduced as the decoder does.

    Attributes:
        failure: When set, `forecast` raises it instead of answering.
        asked: Every kind that was asked for, in order.
    """

    def __init__(self, house: FakeHouse, entity_id: EntityId = WEATHER_ENTITY) -> None:
        self._house = house
        self._entity_id = entity_id
        self.failure: Exception | None = None
        self.asked: list[ForecastKind] = []

    async def forecast(self, kind: ForecastKind) -> tuple[ForecastEntry, ...]:
        """Remember the question; raise the scripted failure or answer from the house."""
        self.asked.append(kind)
        if self.failure is not None:
            raise self.failure
        return typed_forecast(self._house.forecasts.get(self._entity_id, {}).get(kind, []), kind)


def add_weather(house: FakeHouse, clock: Clock) -> None:
    """Add `weather.home` with its current state, and 48 hours and 10 days of forecast."""
    house.add_entity(
        make_entity(WEATHER_ENTITY, platform=WEATHER_HOME.platform, unique_id="elm-home"),
        "cloudy",
        temperature=8.44,
        temperature_unit="°C",
        humidity=81,
        pressure=1009.6,
        pressure_unit="hPa",
        wind_bearing=228.1,
        wind_speed=14.24,
        wind_speed_unit="km/h",
        visibility_unit="km",
        precipitation_unit="mm",
        attribution=_ATTRIBUTION,
        supported_features=3,
    )
    hour = clock.now().replace(minute=0, second=0, microsecond=0)
    noon = hour.replace(hour=12)
    house.forecasts[WEATHER_ENTITY] = {
        ForecastKind.HOURLY: [_row(hour + timedelta(hours=n), n, daily=False) for n in range(48)],
        ForecastKind.DAILY: [_row(noon + timedelta(days=n), n, daily=True) for n in range(10)],
    }


def _row(at: datetime, n: int, *, daily: bool) -> JsonValue:
    row: dict[str, JsonValue] = {
        "datetime": at.isoformat(),
        "condition": _SKIES[n % len(_SKIES)],
        "temperature": round(9.26 + n % 5, 2),
        "precipitation": round(0.14 * (n % 4), 2),
        "precipitation_probability": (n * 15) % 100,
        "wind_speed": round(12.04 + n % 7, 2),
        "wind_bearing": 230.0,
        "humidity": 80,
        "cloud_coverage": 75.0,
        "uv_index": 1.2,
    }
    return row | {"templow": round(3.14 + n % 3, 2)} if daily else row

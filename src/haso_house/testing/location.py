"""Elm Cottage's place on the map, and a `LocationReader` that answers from the house.

The configuration is RAW, as Home Assistant answers `get_config`: the location among the fields
this project must never pass on (its directories, its URLs, the components it loaded). The
coordinates are made up and lie at sea, so they are nobody's house, and they carry more decimals
than any answer may.
"""

from __future__ import annotations

from haso_house.domain import HouseLocation, JsonValue, LocationConfig
from haso_house.testing.fake_house import FakeHouse

ELM_LATITUDE = 49.987654
ELM_LONGITUDE = -12.345678
ELM_PLACE = "Elmford, Westshire"
ELM_LOCATION = LocationConfig(decimals=2, place=ELM_PLACE)
"""policy.yaml's `location` key for Elm Cottage."""


def elm_core_config() -> dict[str, JsonValue]:
    """What Elm Cottage's Home Assistant answers `get_config` with: a fresh copy each time."""
    return {
        "latitude": ELM_LATITUDE,
        "longitude": ELM_LONGITUDE,
        "elevation": 0,
        "unit_system": {"length": "km", "temperature": "°C", "wind_speed": "m/s"},
        "location_name": "Elm Cottage",
        "time_zone": "Europe/London",
        "components": ["calendar", "caldav", "met", "todo", "weather"],
        "config_dir": "/config",
        "allowlist_external_dirs": ["/config/www", "/media"],
        "allowlist_external_urls": [],
        "whitelist_external_dirs": ["/config/www", "/media"],
        "version": "2026.10.1",
        "config_source": "storage",
        "recovery_mode": False,
        "safe_mode": False,
        "state": "RUNNING",
        "external_url": "https://elm-cottage.example",
        "internal_url": "http://homeassistant.local:8123",
        "currency": "GBP",
        "country": "GB",
        "language": "en-GB",
        "radius": 100,
        "debug": False,
    }


def add_location(house: FakeHouse) -> None:
    """Give the house Home Assistant's own configuration, as onboarding leaves one."""
    house.core_config = elm_core_config()


class HouseLocationReader:
    """A `LocationReader` over a `FakeHouse`: its RAW configuration, reduced as the decoder does.

    Attributes:
        failure: When set, `location` raises it instead of answering.
        asked: How many times it was asked.
    """

    def __init__(self, house: FakeHouse) -> None:
        self._house = house
        self.failure: Exception | None = None
        self.asked = 0

    async def location(self) -> HouseLocation:
        """Count the question; raise the scripted failure or answer from the house."""
        self.asked += 1
        if self.failure is not None:
            raise self.failure
        return HouseLocation.of(self._house.core_config)

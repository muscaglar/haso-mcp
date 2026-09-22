"""`WeatherHa`: the forecast of the ONE configured weather entity, and nothing a caller could aim.

A read that is sent as a service call is where a wider door would open: so the facade takes a
forecast KIND and nothing else, finds its entity by the policy's reference on the mirror, and
builds the one request type that can only name a weather entity.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from haso_house.domain import (
    CallService,
    EntityRef,
    ForecastKind,
    GetWeatherForecast,
)
from haso_house.ha import WeatherHa
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseUnavailableError,
)
from haso_house.testing import WEATHER_HOME, Elm, make_entity
from tests.ha_facades.voice_rig import VoiceRig, voice_rig


def _facade(rig: VoiceRig, ref: EntityRef = WEATHER_HOME) -> WeatherHa:
    return WeatherHa(rig.link, rig.view, ref)


def test_the_facade_offers_one_read_that_takes_a_kind_and_nothing_to_aim_with() -> None:
    public = {name for name, _ in inspect.getmembers(WeatherHa) if not name.startswith("_")}
    asked = inspect.signature(WeatherHa.forecast).parameters

    assert public == {"forecast"}
    assert list(asked) == ["self", "kind"]  # no domain, no service, no entity id


@pytest.mark.parametrize("kind", list(ForecastKind))
async def test_it_asks_for_the_forecast_of_the_configured_entity_and_changes_nothing(
    kind: ForecastKind,
) -> None:
    rig = voice_rig()
    before = rig.house.states()

    entries = await _facade(rig).forecast(kind)

    assert rig.link.asked == [GetWeatherForecast(Elm.weather, kind)]
    assert rig.link.timeouts == [10.0]
    assert entries and all(entry.condition for entry in entries)
    assert not [request for request in rig.link.asked if isinstance(request, CallService)]
    assert rig.link.service_calls == () and rig.house.states() == before


async def test_the_entity_is_found_by_its_reference_whatever_it_is_called_today() -> None:
    rig = voice_rig()
    garden = make_entity("weather.forecast_garden", platform="met", unique_id="elm-garden")
    rig.house.add_entity(garden, "sunny")
    rig.resync()

    await _facade(rig, garden.ref).forecast(ForecastKind.DAILY)

    assert rig.link.asked == [GetWeatherForecast(garden.entity_id, ForecastKind.DAILY)]


@pytest.mark.parametrize(
    "ref",
    [
        EntityRef("weather", "met", "nobody-has-this"),
        EntityRef("weather", "hue", "elm-hallway-ceiling"),  # the unique id of a LIGHT
    ],
    ids=["resolves to nothing", "another domain's unique id"],
)
async def test_a_reference_that_is_no_weather_entity_of_the_house_asks_nothing(
    ref: EntityRef,
) -> None:
    rig = voice_rig()

    with pytest.raises(HouseUnavailableError):
        await _facade(rig, ref).forecast(ForecastKind.DAILY)

    assert rig.link.asked == []


async def test_an_unsynced_mirror_and_a_refusing_house_reach_the_caller_as_house_errors() -> None:
    rig = voice_rig()
    rig.link.fail_next(GetWeatherForecast, HaRequestFailedError("service_not_found"))

    with pytest.raises(HaRequestFailedError):
        await _facade(rig).forecast(ForecastKind.DAILY)

    rig.view.replace(None)  # the link went down: the mirror serves no snapshot
    with pytest.raises(HouseNotSyncedError):
        await _facade(rig).forecast(ForecastKind.DAILY)


async def test_a_forecast_that_never_comes_is_given_up_on_after_ten_virtual_seconds() -> None:
    rig = voice_rig()
    rig.link.hold(GetWeatherForecast)
    read = asyncio.ensure_future(_facade(rig).forecast(ForecastKind.HOURLY))

    await rig.clock.advance(9.9)
    assert not read.done()
    await rig.clock.advance(0.1)

    with pytest.raises(HaRequestTimeoutError):
        await read

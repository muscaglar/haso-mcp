"""`WeatherHa`: the forecast of the ONE configured weather entity, and nothing a caller could aim.

A read that is sent as a service call is where a wider door would open: so the facade takes a
forecast KIND and nothing else, finds its entity by the policy's reference on the mirror, and
builds the one request type that can only name a weather entity.
"""

from __future__ import annotations

import inspect

import pytest

from haso_house.domain import EntityRef, ForecastKind
from haso_house.ha import WeatherHa
from haso_house.ports import HouseUnavailableError
from tests.ha_facades.voice_rig import voice_rig


def test_the_facade_offers_one_read_that_takes_a_kind_and_nothing_to_aim_with() -> None:
    public = {name for name, _ in inspect.getmembers(WeatherHa) if not name.startswith("_")}
    asked = inspect.signature(WeatherHa.forecast).parameters

    assert public == {"forecast"}
    assert list(asked) == ["self", "kind"]  # no domain, no service, no entity id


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
        await WeatherHa(rig.link, rig.view, ref).forecast(ForecastKind.DAILY)

    assert rig.link.asked == []

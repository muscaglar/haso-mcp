"""The `weather` use case: what is left of today, whose day a day is, and what cannot be read.

What `now`, `tomorrow` and `week` answer, and what a hostile provider gets through, is in
tests/e2e/test_weather.py. Elm Cottage's weather entity reports cloudy at 8.4 degrees, and its
provider sends 48 hours and ten days of RAW forecast. The clock stands at Monday 2 March 2026,
08:00 UTC.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from haso_house.domain import (
    SPOKEN_OFF,
    EntityRef,
    EntryPoint,
    EnvelopeStatus,
    HaConnectionId,
    HouseSnapshot,
    ReasonCode,
    SpokenConfig,
    SpokenForms,
    ToolEnvelope,
    WeatherConfig,
    WeatherRequest,
    WeatherWhen,
)
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
)
from haso_house.testing import (
    ELM_WEATHER,
    Elm,
    FakeClock,
    FakeHouse,
    HouseWeather,
    RecordingCallGuard,
    StaticHouseView,
    call_context,
    elm_cottage,
    kitchen_node,
    make_entity,
)
from haso_house.usecases import WeatherService

NOW = {"condition": "cloudy", "temperature": 8.4, "humidity": 81, "wind_speed": 14.2}
UNITS = {"temperature": "°C", "wind_speed": "km/h", "precipitation": "mm"}
NOT_NOW = (EnvelopeStatus.UNAVAILABLE, ReasonCode.HISTORY_UNAVAILABLE)


@dataclass(slots=True)
class Rig:
    clock: FakeClock
    house: FakeHouse
    view: StaticHouseView
    guard: RecordingCallGuard
    reader: HouseWeather
    service: WeatherService

    def resync(self) -> None:
        self.view.replace(_snapshot(self.house, self.clock))

    async def ask(self, when: WeatherWhen) -> ToolEnvelope:
        # The adapter's tool name is NOT trusted: the use case fixes it itself.
        ctx = call_context(kitchen_node(), EntryPoint.FIND)
        return await self.service.weather(ctx, WeatherRequest(when))


def _snapshot(house: FakeHouse, clock: FakeClock) -> HouseSnapshot:
    registries = house.registries()
    return HouseSnapshot.build(
        entities=registries.entities,
        areas=registries.areas,
        states=house.states(),
        synced_at=clock.now(),
        connection_id=HaConnectionId("connection-1"),
    )


def rig(config: WeatherConfig = ELM_WEATHER, spoken: SpokenForms = SPOKEN_OFF) -> Rig:
    clock = FakeClock()
    house = elm_cottage(clock)
    view, guard, reader = (
        StaticHouseView(_snapshot(house, clock)),
        RecordingCallGuard(),
        HouseWeather(house),
    )
    service = WeatherService(guard, view, reader, config, clock, spoken=spoken)
    return Rig(clock, house, view, guard, reader, service)


def _times(envelope: ToolEnvelope) -> list[str]:
    detail: Any = envelope.detail
    return [entry["time"] for entry in detail["forecast"]]


async def test_today_is_hour_by_hour_what_is_left_of_the_day() -> None:
    at = rig()

    envelope = await at.ask(WeatherWhen.TODAY)

    detail: Any = envelope.detail
    assert [kind.value for kind in at.reader.asked] == ["hourly"]
    assert (detail["when"], detail["now"], detail["units"]) == ("today", NOW, UNITS)
    assert _times(envelope)[0] == "2026-03-02T08:00:00+00:00"  # the hour that is running
    assert _times(envelope)[-1] == "2026-03-02T23:00:00+00:00" and len(_times(envelope)) == 16
    assert detail["forecast"][0] == {
        "time": "2026-03-02T08:00:00+00:00",
        "condition": "cloudy",
        "temperature": 9.3,
        "precipitation": 0.0,
        "precipitation_probability": 0,
        "wind_speed": 12.0,
    }


@pytest.mark.parametrize(
    ("zone", "tomorrow"),
    [
        ("UTC", "2026-03-03T12:00:00+00:00"),
        ("America/Los_Angeles", "2026-03-03T12:00:00+00:00"),  # 04:00 of THEIR 3rd
        (
            "Pacific/Auckland",
            "2026-03-02T12:00:00+00:00",
        ),  # noon UTC of the 2nd is THEIR 3rd, 01:00
    ],
)
async def test_a_day_is_a_day_of_the_policys_time_zone(zone: str, tomorrow: str) -> None:
    at = rig(replace(ELM_WEATHER, timezone=zone))

    envelope = await at.ask(WeatherWhen.TOMORROW)

    assert _times(envelope) == [tomorrow]


async def test_late_in_the_evening_today_is_short_and_never_reaches_into_tomorrow() -> None:
    at = rig()
    await at.clock.advance(15.5 * 3600)  # 23:30

    envelope = await at.ask(WeatherWhen.TODAY)

    assert _times(envelope) == ["2026-03-02T23:00:00+00:00"]


async def test_spoken_forms_say_each_number_and_each_hour_in_the_weathers_own_zone() -> None:
    # The forms come in London's zone; the weather's days and hours are those of ITS zone, which
    # is New York's here: 08:00 UTC is three in the morning there.
    london = SpokenForms.of(SpokenConfig(), ZoneInfo("Europe/London"))
    at = rig(replace(ELM_WEATHER, timezone="America/New_York"), spoken=london)

    envelope = await at.ask(WeatherWhen.TODAY)

    detail: Any = envelope.detail
    assert detail["now"] == NOW | {
        "spoken": {
            "temperature": "eight and a half degrees",
            "humidity": "eighty-one per cent",
            "wind_speed": "fourteen kilometres an hour",
        }
    }
    assert detail["forecast"][0]["spoken"] == {
        "time": "today at three o'clock in the morning",
        "temperature": "nine and a half degrees",
        "precipitation": "zero millimetres",
        "precipitation_probability": "zero per cent",
        "wind_speed": "twelve kilometres an hour",
    }
    assert detail["units"] == UNITS, "the units are as they were: the words are beside them"


async def test_a_number_in_a_unit_the_entity_does_not_report_is_not_said() -> None:
    at = rig(spoken=SpokenForms.of(SpokenConfig(), ZoneInfo("Europe/London")))
    at.house.set_state(Elm.weather, "cloudy", temperature_unit="K", wind_speed_unit="furlongs")
    at.resync()

    envelope = await at.ask(WeatherWhen.NOW)

    detail: Any = envelope.detail
    assert detail["now"]["spoken"] == {"humidity": "eighty-one per cent"}


@pytest.mark.parametrize(
    "failure",
    [
        HaRequestTimeoutError("no answer in 10 s"),
        HaRequestFailedError("undecodable_reply"),
        HouseUnavailableError("the link is down"),
    ],
    ids=["timed out", "refused, or not a forecast", "link down"],
)
async def test_a_forecast_that_cannot_be_read_now_is_said_so_and_never_raised(
    failure: Exception,
) -> None:
    at = rig()
    at.reader.failure = failure

    envelope = await at.ask(WeatherWhen.WEEK)
    still_now = await at.ask(WeatherWhen.NOW)  # which needs no forecast at all

    assert (envelope.status, envelope.reason) == NOT_NOW
    assert (envelope.say, envelope.detail) == ("I can't look that up right now.", None)
    assert still_now.status is EnvelopeStatus.OK


@pytest.mark.parametrize(
    "case", ["resolves to nothing", "resolves to two", "has no state", "mirror not synced"]
)
async def test_a_reference_that_does_not_name_one_readable_entity_is_not_read(case: str) -> None:
    config = ELM_WEATHER
    if case == "resolves to nothing":
        config = WeatherConfig(EntityRef("weather", "met", "nobody-has-this"))
    at = rig(config)
    if case == "resolves to two":
        twin = make_entity("weather.home_again", platform="met", unique_id="elm-home")
        at.house.add_entity(twin, "sunny")
        at.resync()
    elif case == "has no state":
        snapshot = _snapshot(at.house, at.clock)
        at.view.replace(replace(snapshot, states={}))
    elif case == "mirror not synced":
        at.view.replace(None)

    envelope = await at.ask(WeatherWhen.NOW)

    unsynced = (EnvelopeStatus.UNAVAILABLE, ReasonCode.HOUSE_NOT_SYNCED)
    assert (envelope.status, envelope.reason) == (unsynced if "synced" in case else NOT_NOW)
    assert at.reader.asked == []


async def test_every_call_is_admitted_as_weather_and_concluded_once_with_when_and_no_data() -> None:
    at = rig()

    await at.ask(WeatherWhen.TOMORROW)
    at.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)
    limited = await at.ask(WeatherWhen.WEEK)

    assert [ctx.tool for ctx, _ in at.guard.admitted] == [EntryPoint.WEATHER] * 2
    assert [(c.ctx.tool, c.text) for c in at.guard.concluded] == [
        (EntryPoint.WEATHER, "tomorrow"),
        (EntryPoint.WEATHER, "week"),
    ]
    assert limited.reason is ReasonCode.RATE_LIMITED
    assert [kind.value for kind in at.reader.asked] == ["daily"]  # the refused call read nothing

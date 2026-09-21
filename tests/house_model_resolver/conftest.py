"""Fixtures for the mirror's tests: Elm Cottage behind a fake link, on a virtual clock."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from haso_house.house_model import HouseModel
from haso_house.testing.elm_cottage import elm_cottage
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.house_model_resolver.mirror_runner import MirrorRunner


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def house(clock: FakeClock) -> FakeHouse:
    return elm_cottage(clock)


@pytest.fixture
def link(house: FakeHouse, clock: FakeClock) -> FakeHaLink:
    return FakeHaLink(house, clock)


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()


@pytest.fixture
def model(link: FakeHaLink, clock: FakeClock, telemetry: RecordingTelemetry) -> HouseModel:
    return HouseModel(link, clock, telemetry)


@pytest.fixture
async def runner(clock: FakeClock) -> AsyncIterator[MirrorRunner]:
    mirror_runner = MirrorRunner(clock)
    yield mirror_runner
    await mirror_runner.stop_all()

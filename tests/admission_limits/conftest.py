"""Fixtures every test of this package shares: virtual time and recorded telemetry."""

from __future__ import annotations

import pytest

from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()

"""Fixtures of the key registry's tests: virtual time and the strict telemetry recorder."""

from __future__ import annotations

import pytest

from haso_house.testing import FakeClock, RecordingTelemetry


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()

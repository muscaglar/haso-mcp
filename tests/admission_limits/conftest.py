"""Fixtures every test of this package shares: virtual time, recorded telemetry, an open guard."""

from __future__ import annotations

import pytest

from haso_house.testing import FakeClock, InMemoryAuditSink, OpenLimiter, RecordingTelemetry
from haso_house.usecases import Admission


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()


@pytest.fixture
def limiter() -> OpenLimiter:
    return OpenLimiter()


@pytest.fixture
def sink() -> InMemoryAuditSink:
    return InMemoryAuditSink()


@pytest.fixture
def guard(
    limiter: OpenLimiter, sink: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> Admission:
    """Over a limiter that never refuses. A test module may put its own `sink` under it."""
    return Admission(limiter, sink, clock, telemetry)

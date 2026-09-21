"""Fixtures of the gate tests: the real journal and gate over the doubles of their ports."""

from __future__ import annotations

from typing import Protocol

import pytest
from starlette.types import ASGIApp

from haso_house.testing import (
    FakeClock,
    InMemoryAuditSink,
    RecordingTelemetry,
    StaticClientDirectory,
)
from haso_mcp.auth_journal import AuthJournal
from haso_mcp.gate import GateSettings, PreAuthGate
from tests.http_gate.harness import SETTINGS, KeyedApp, gate_clients


class GateFactory(Protocol):
    """Builds a gate over any inner app, sharing the test's journal, clock and telemetry."""

    def __call__(self, app: ASGIApp, settings: GateSettings = SETTINGS) -> PreAuthGate: ...


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()


@pytest.fixture
def audit() -> InMemoryAuditSink:
    return InMemoryAuditSink()


@pytest.fixture
def directory(clock: FakeClock) -> StaticClientDirectory:
    return StaticClientDirectory(gate_clients(), clock)


@pytest.fixture
def journal(
    audit: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> AuthJournal:
    return AuthJournal(audit, clock, telemetry)


@pytest.fixture
def app(directory: StaticClientDirectory) -> KeyedApp:
    return KeyedApp(directory)


@pytest.fixture
def gate(
    app: KeyedApp,
    directory: StaticClientDirectory,
    journal: AuthJournal,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
) -> PreAuthGate:
    return PreAuthGate(app, SETTINGS, directory.authenticate, journal, clock, telemetry)


@pytest.fixture
def gate_over(
    directory: StaticClientDirectory,
    journal: AuthJournal,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
) -> GateFactory:
    def build(app: ASGIApp, settings: GateSettings = SETTINGS) -> PreAuthGate:
        return PreAuthGate(app, settings, directory.authenticate, journal, clock, telemetry)

    return build

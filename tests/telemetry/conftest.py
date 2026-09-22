"""Fixtures that keep the telemetry tests from leaking process-wide state into other tests."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from types import ModuleType

import pytest
from _pytest.logging import LogCaptureHandler
from opentelemetry import trace
from opentelemetry.trace import TracerProvider

from haso_house.telemetry.logging import ROOT_HANDLER_NAME
from tests.telemetry.wiring import OTLP_MODULE, ScriptedExporter


@pytest.fixture(autouse=True)
def root_logging_is_given_back() -> Iterator[None]:
    """`configure_logging` owns the root logger: undo that after the test.

    Its handler comes off, and the handlers it took off go back on, except pytest's capture
    handlers: pytest hangs a fresh pair on the root logger for each phase of a test and removes
    it itself, so putting an earlier phase's pair back would leave it there for the whole run.
    """
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    yield
    for handler in [known for known in root.handlers if known.get_name() == ROOT_HANDLER_NAME]:
        root.removeHandler(handler)
    for handler in before:
        if handler not in root.handlers and not isinstance(handler, LogCaptureHandler):
            root.addHandler(handler)
    root.setLevel(level)


@pytest.fixture(autouse=True)
def registered_providers(monkeypatch: pytest.MonkeyPatch) -> list[TracerProvider]:
    """Catch what `build_tracer` registers globally, instead of changing the real global.

    Every test starts with no provider registered, whatever an earlier test of this process
    (one that built the whole server) left in the real global.
    """
    registered: list[TracerProvider] = []
    monkeypatch.setattr(trace, "get_tracer_provider", trace.ProxyTracerProvider)
    monkeypatch.setattr(trace, "set_tracer_provider", registered.append)
    return registered


@pytest.fixture
def otlp_installed(monkeypatch: pytest.MonkeyPatch) -> list[ScriptedExporter]:
    """Pretend the `otlp` extra is installed; returns the exporters that get built."""
    built: list[ScriptedExporter] = []

    def otlp_span_exporter(*, endpoint: str, timeout: float) -> ScriptedExporter:
        built.append(ScriptedExporter(endpoint=endpoint, timeout=timeout))
        return built[-1]

    module = ModuleType(OTLP_MODULE)
    module.__dict__["OTLPSpanExporter"] = otlp_span_exporter
    monkeypatch.setitem(sys.modules, OTLP_MODULE, module)
    return built


@pytest.fixture
def otlp_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the import fail as it does without the extra, whether or not it is installed."""
    monkeypatch.setitem(sys.modules, OTLP_MODULE, None)

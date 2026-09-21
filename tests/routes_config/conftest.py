"""Fixtures of the routes and settings tests."""

from __future__ import annotations

import pytest

from tests.routes_config.hook_harness import HookHarness


@pytest.fixture
def harness() -> HookHarness:
    """The plain routes on fresh doubles: a scripted use case, a fake clock, recorded telemetry."""
    return HookHarness()

"""Fixtures for the tests of the Home Assistant link."""

from __future__ import annotations

import pytest

from tests.ha_link.harness import Harness


@pytest.fixture
def harness() -> Harness:
    """The real link over a scripted Home Assistant, in standalone mode."""
    return Harness()

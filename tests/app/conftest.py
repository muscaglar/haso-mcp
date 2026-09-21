"""Fixtures of the composition tests: Elm Cottage's doubles, and a container that is running."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest

from tests.app.harness import Elm, Running


@pytest.fixture
def elm() -> Elm:
    return Elm()


@pytest.fixture
async def running(elm: Elm, tmp_path: Path) -> AsyncGenerator[Running]:
    """Elm Cottage, started: clients loaded, the mirror synced, every background service up."""
    served = await Running.start(elm, elm.container(tmp_path))
    assert not served.serving.done(), "the container did not start"
    yield served
    await served.stop()

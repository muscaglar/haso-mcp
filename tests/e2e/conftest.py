"""The one fixture of the end-to-end suite: Elm Cottage, running behind the real ASGI app.

`open_cottage` builds a `Container` whose whole outside world is a double (`Overrides`: the
in-memory house behind `FakeHaLink`, `FakeClock`, `SequentialIdSource`, `RecordingTelemetry`,
`InMemoryAuditSink`, `InMemoryOutboxStore`, `InMemoryKeySource(elm_clients())`, `elm_policy()`)
and starts its lifespan. Every test gets a cottage of its own: challenges, taint and rate limits
are in-process state, and no scenario may inherit another's.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest

from tests.e2e.harness import Cottage, open_cottage


@pytest.fixture
async def cottage() -> AsyncGenerator[Cottage]:
    async with open_cottage() as running:
        yield running

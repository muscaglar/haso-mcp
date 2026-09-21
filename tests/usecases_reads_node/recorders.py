"""Recorder doubles: canned answers, answers shaped like the real facade's, and no answer at all."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

from haso_house.domain.readings import (
    MAX_RECORDER_ROWS,
    NumericSummary,
    RecorderWindow,
    StateSample,
)
from haso_house.testing.fake_recorder import FakeRecorder

_LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


class CannedRecorder:
    """A `RecorderReader` that answers what it was given and remembers the windows it was asked."""

    def __init__(
        self, history: tuple[StateSample, ...] = (), statistics: tuple[NumericSummary, ...] = ()
    ) -> None:
        self._history = history
        self._statistics = statistics
        self.windows: list[RecorderWindow] = []

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        self.windows.append(window)
        return self._history

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        self.windows.append(window)
        return self._statistics


class CarriedStateRecorder:
    """A `RecorderReader` whose history has the shape of the real facade's reply.

    The facade asks Home Assistant for the state each entity was in when the window BEGAN, and
    that row comes back stamped with the window's start, whenever the state really began. The
    changes inside the window follow it. `memory` is the in-memory house's own recorder, which
    by itself returns the rows inside the window only.
    """

    def __init__(self, memory: FakeRecorder) -> None:
        self._memory = memory
        self.windows: list[RecorderWindow] = []

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        self.windows.append(window)
        ever = self._memory.history(replace(window, start=_LONG_AGO, max_rows=MAX_RECORDER_ROWS))
        rows: list[StateSample] = []
        for entity_id in window.entity_ids:
            own = [sample for sample in ever if sample.entity_id == entity_id]
            before = [sample for sample in own if sample.at <= window.start]
            if before:
                rows.append(StateSample(entity_id, before[-1].state, window.start))
            rows += [sample for sample in own if sample.at > window.start]
        return tuple(sorted(rows, key=lambda sample: sample.at)[-window.max_rows :])

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        self.windows.append(window)
        return self._memory.statistics(window)


class HungRecorder:
    """A `RecorderReader` that never answers, and notices when its caller gives up on it."""

    def __init__(self) -> None:
        self.cancelled = 0

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        await self._hang()
        return ()

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        await self._hang()
        return ()

    async def _hang(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise

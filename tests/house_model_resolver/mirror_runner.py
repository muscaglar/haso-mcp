"""Starting and stopping `HouseModel.run` in tests, on a virtual clock."""

from __future__ import annotations

import asyncio
import contextlib

from haso_house.house_model import HouseModel
from haso_house.testing.fake_clock import FakeClock


class MirrorRunner:
    """Starts `HouseModel.run` as a task, and makes sure no test leaves one running."""

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self, model: HouseModel) -> asyncio.Task[None]:
        """Start the mirror and let it get as far as it can without time passing."""
        task = asyncio.create_task(model.run())
        self._tasks.append(task)
        await self._clock.settle()
        return task

    async def stop(self, task: asyncio.Task[None]) -> None:
        """Cancel one mirror task and wait until it has cleaned up."""
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def stop_all(self) -> None:
        for task in self._tasks:
            await self.stop(task)

"""What the mirror's tests stand on: a runner for `HouseModel.run` and a tap on the fake link."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

from haso_house.domain import HaConnectionId, HaRequest, HouseEvent
from haso_house.house_model import HouseModel
from haso_house.ports import HouseEventListener, Unsubscribe
from haso_house.testing import FakeClock, FakeHaLink

# ------------------------------------------------------------------------------------------------
# Starting and stopping `HouseModel.run` in tests, on a virtual clock.
# ------------------------------------------------------------------------------------------------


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


# ------------------------------------------------------------------------------------------------
# A tap on the frozen fake link, for what a test needs to see or do that the fake keeps private.
#
# Everything is answered by the `FakeHaLink` inside. The tap only lets a test (a) hand the listeners
# an event the in-memory house has no method for, such as an entity disappearing, (b) act in the
# moment between the link reading a reply and the asking task getting to see it (on a real
# connection the receive loop can dispatch the NEXT event in that moment), and (c) count who is
# still listening.
# ------------------------------------------------------------------------------------------------


class TappedLink:
    """A `HaLink` that delegates to a `FakeHaLink` and adds a few hooks for tests.

    Attributes:
        after_reply: Called with each request once its reply exists, before the asker sees it.
    """

    def __init__(self, inner: FakeHaLink) -> None:
        self._inner = inner
        self._listeners: list[HouseEventListener] = []
        self.after_reply: Callable[[HaRequest[Any]], None] | None = None

    @property
    def connection_id(self) -> HaConnectionId | None:
        return self._inner.connection_id

    @property
    def listener_count(self) -> int:
        """How many listeners are registered right now."""
        return len(self._listeners)

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        reply = await self._inner.ask(request, timeout_s=timeout_s)
        if self.after_reply is not None:
            self.after_reply(request)
        return reply

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        self._listeners.append(listener)
        unsubscribe_inner = self._inner.listen(listener)

        def unsubscribe() -> None:
            unsubscribe_inner()
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def deliver(self, event: HouseEvent) -> None:
        """Hand `event` to every listener, as the receive loop of a real link would."""
        for listener in list(self._listeners):
            listener(event)

"""A tap on the frozen fake link, for what a test needs to see or do that the fake keeps private.

Everything is answered by the `FakeHaLink` inside. The tap only lets a test (a) hand the listeners
an event the in-memory house has no method for, such as an entity disappearing, (b) act in the
moment between the link reading a reply and the asking task getting to see it (on a real
connection the receive loop can dispatch the NEXT event in that moment), and (c) count who is
still listening.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from haso_house.domain.ha_requests import HaRequest
from haso_house.domain.house_events import HouseEvent
from haso_house.domain.ids import HaConnectionId
from haso_house.ports.ha_link import HouseEventListener, Unsubscribe
from haso_house.testing.fake_ha_link import FakeHaLink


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

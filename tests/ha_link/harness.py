"""The real link, wired to a scripted Home Assistant, a virtual clock and a strict recorder."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

from haso_house.domain.house_events import HouseEvent
from haso_house.ha.link import LinkSettings, WsHaLink
from haso_house.ha.testing.fake_ha import ScriptedTransport
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.recording_telemetry import RecordingTelemetry

ELM_URL = "ws://homeassistant.test:8123/api/websocket"
ELM_TOKEN = "elm-cottage-long-lived-test-token"
SUPERVISOR_TOKEN = "elm-cottage-supervisor-test-token"


def settings(
    mode: Literal["standalone", "supervisor"] = "standalone", **overrides: float
) -> LinkSettings:
    """Link settings for Elm Cottage; `overrides` change the timeouts."""
    if mode == "supervisor":
        return LinkSettings("supervisor", "", SUPERVISOR_TOKEN, **overrides)
    return LinkSettings("standalone", ELM_URL, ELM_TOKEN, **overrides)


@dataclass
class Harness:
    """Everything a link test touches. `events` collects what a listener hears, in order."""

    link_settings: LinkSettings = field(default_factory=settings)
    clock: FakeClock = field(default_factory=FakeClock)
    transport: ScriptedTransport = field(default_factory=ScriptedTransport)
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    ids: SequentialIdSource = field(default_factory=lambda: SequentialIdSource("connection"))
    events: list[HouseEvent] = field(default_factory=list[HouseEvent])
    link: WsHaLink = field(init=False)

    def __post_init__(self) -> None:
        self.link = WsHaLink(
            self.link_settings, self.transport, self.clock, self.ids, self.telemetry
        )
        self.link.listen(self.events.append)

    async def until(self, condition: Callable[[], bool], *, rounds: int = 20) -> None:
        """Let tasks run, without moving time, until `condition` holds."""
        for _ in range(rounds):
            if condition():
                return
            await self.clock.settle()
        raise AssertionError("the condition never came true")

    @asynccontextmanager
    async def running(self, *, wait_until_up: bool = True) -> AsyncGenerator[asyncio.Task[None]]:
        """Run the link for the length of the block, then cancel it and wait for it to end."""
        task = asyncio.ensure_future(self.link.run())
        try:
            if wait_until_up:
                await self.until(lambda: self.link.connection_id is not None)
            else:
                await self.clock.settle()
            yield task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

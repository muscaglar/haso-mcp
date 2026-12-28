"""The real link wired to a scripted Home Assistant, and Home Assistant-shaped payloads for it."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from haso_house.domain import HouseEvent
from haso_house.ha import LinkSettings, WsHaLink
from haso_house.testing import FakeClock, RecordingTelemetry, SequentialIdSource
from tests.ha_link.scripted_transport import ScriptedTransport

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


ELM_TIME = "2026-03-02T08:00:00+00:00"

type Json = dict[str, Any]


def state_json(
    entity_id: str,
    state: str = "on",
    *,
    changed: str = ELM_TIME,
    updated: str | None = None,
    **attributes: Any,
) -> Json:
    """One state as the state dump and state_changed events carry it."""
    return {
        "entity_id": entity_id,
        "state": state,
        "attributes": attributes,
        "last_changed": changed,
        "last_updated": updated or changed,
        "context": {"id": "01HZX", "parent_id": None, "user_id": None},
    }


def entity_row(
    entity_id: str, *, platform: str = "hue", unique_id: str | int | None = None, **fields: Any
) -> Json:
    """One row of the entity registry LIST: no aliases, no device class."""
    row: Json = {
        "entity_id": entity_id,
        "platform": platform,
        "unique_id": unique_id if unique_id is not None else f"elm-{entity_id.split('.')[1]}",
        "area_id": None,
        "device_id": None,
        "labels": [],
        "name": None,
        "original_name": None,
        "disabled_by": None,
        "hidden_by": None,
        "entity_category": None,
    }
    return {**row, **fields}


def device_row(
    device_id: str, *, area_id: str | None = None, labels: list[str] | None = None
) -> Json:
    """One row of the device registry list."""
    return {"id": device_id, "area_id": area_id, "labels": labels or [], "name": "A device"}


def child_device_row(
    device_id: str,
    parent_device_id: str,
    *,
    area_id: str | None = None,
    labels: list[str] | None = None,
) -> Json:
    """One row of a CHILD device (one channel of a relay), as Home Assistant 2026.12 lists it."""
    row = device_row(device_id, area_id=area_id, labels=labels)
    return {**row, "parent_device_id": parent_device_id}


def area_row(area_id: str, name: str, aliases: list[str] | None = None) -> Json:
    """One row of the area registry list."""
    return {"area_id": area_id, "name": name, "aliases": aliases or [], "floor_id": None}


def extended_entry(entity_id: str, **fields: Any) -> Json:
    """One EXTENDED registry entry: what the list leaves out."""
    entry: Json = {
        "entity_id": entity_id,
        "aliases": [],
        "device_class": None,
        "original_device_class": None,
        "capabilities": None,
    }
    return {**entry, **fields}


def state_changed_data(entity_id: str, old: str | None, new: str | None) -> Json:
    """The data of a state_changed event; None means the entity appeared or was removed."""
    return {
        "entity_id": entity_id,
        "old_state": None if old is None else state_json(entity_id, old),
        "new_state": None if new is None else state_json(entity_id, new),
    }

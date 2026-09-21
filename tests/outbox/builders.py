"""What every outbox test starts from: the cast, a draft, and an outbox standing on doubles."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import AnnouncementDraft, OutboxItem, OutboxPriority
from haso_house.outbox import Outbox
from haso_house.ports.stores import OutboxStore
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.memory_stores import InMemoryOutboxStore
from haso_house.testing.recording_telemetry import RecordingTelemetry

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
HOOKS = ClientId("house-automations")
URI_SECRET = b"elm-cottage-uri-secret-for-tests"


@dataclass(frozen=True, slots=True)
class Rig:
    """An outbox and the doubles it stands on, so a test can poke and inspect each of them."""

    outbox: Outbox
    store: OutboxStore
    clock: FakeClock
    telemetry: RecordingTelemetry


def build_rig(
    store: OutboxStore | None = None,
    clock: FakeClock | None = None,
    *,
    uri_secret: bytes = URI_SECRET,
    id_prefix: str = "item",
) -> Rig:
    """Build an outbox on doubles; pass the first rig's store and clock to imitate a restart."""
    store = InMemoryOutboxStore() if store is None else store
    clock = FakeClock() if clock is None else clock
    telemetry = RecordingTelemetry()
    ids = SequentialIdSource(id_prefix)
    return Rig(Outbox(store, clock, ids, telemetry, uri_secret=uri_secret), store, clock, telemetry)


def draft(
    text: str = "The washing machine has finished.",
    target: ClientId = KITCHEN,
    priority: OutboxPriority = OutboxPriority.NORMAL,
    ttl_s: float = 300.0,
) -> AnnouncementDraft:
    """Return what the announce hook would hand over."""
    return AnnouncementDraft(target, text, priority, ttl_s)


async def waiting(rig: Rig, client_id: ClientId = KITCHEN) -> list[str]:
    """Return the texts a client would be given right now, in delivery order."""
    items = await rig.outbox.read(rig.outbox.uri_for(client_id), client_id)
    return [item.text for item in items]


def stored_item(item_id: str, text: str = "The washing machine has finished.") -> OutboxItem:
    """Return an item as a store would be handed it, for tests that bypass the queue."""
    return OutboxItem(
        item_id=OutboxItemId(item_id),
        client_id=KITCHEN,
        text=text,
        priority=OutboxPriority.NORMAL,
        created_at=ELM_EPOCH,
        expires_at=ELM_EPOCH + timedelta(minutes=5),
        tainted=True,
        posted_by=HOOKS,
    )


def records_in(path: Path) -> list[bytes]:
    """Return the records of an outbox file, one per line."""
    return [line for line in path.read_bytes().split(b"\n") if line.strip()]


class HeldStore(InMemoryOutboxStore):
    """An in-memory store whose writes wait at a gate, to play a disk that hangs or is slow.

    It is a coroutine, so a write its caller gives up on is cancelled cleanly. The real store
    works in a thread, which is not: never conclude from this double what happens to the file.
    """

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()
        self.gate.set()

    async def put(self, item: OutboxItem) -> None:
        """Store the item once the gate is open."""
        await self.gate.wait()
        await super().put(item)

    async def discard(self, item_id: OutboxItemId) -> None:
        """Forget the item once the gate is open."""
        await self.gate.wait()
        await super().discard(item_id)

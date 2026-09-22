"""The announcement queue's promises, held against the double AND the real Outbox.

Every use case that queues or delivers an announcement is tested on the double. If it were kinder
than the Outbox (another order, a later expiry, a second acknowledgement), those tests would prove
nothing. The Outbox's own tests hold the fine print: durability, telemetry, the restart.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    MAX_OUTBOX_DEPTH,
    AckResult,
    AnnouncementDraft,
    ClientId,
    OutboxAck,
    OutboxItemId,
    OutboxPriority,
)
from haso_house.outbox import Outbox
from haso_house.ports import AnnouncementQueue, OutboxAccessError, OutboxFullError
from haso_house.testing import (
    FakeClock,
    InMemoryAnnouncementQueue,
    InMemoryOutboxStore,
    RecordingTelemetry,
    SequentialIdSource,
)

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(params=["double", "real"])
def queue(request: pytest.FixtureRequest, clock: FakeClock) -> AnnouncementQueue:
    ids = SequentialIdSource("item")
    if request.param == "double":
        return InMemoryAnnouncementQueue(clock, ids)
    secret = b"elm-cottage-outbox-uri-secret-00"
    return Outbox(InMemoryOutboxStore(), clock, ids, RecordingTelemetry(), uri_secret=secret)


async def test_a_node_reads_its_own_items_high_priority_first_then_oldest_first(
    queue: AnnouncementQueue, clock: FakeClock
) -> None:
    await queue.enqueue(AnnouncementDraft(KITCHEN, "The washing machine has finished."))
    await clock.advance(1)
    await queue.enqueue(AnnouncementDraft(KITCHEN, "The dryer has finished."))
    await clock.advance(1)
    await queue.enqueue(AnnouncementDraft(KITCHEN, "Smoke!", OutboxPriority.HIGH))
    await queue.enqueue(AnnouncementDraft(LOUNGE, "Dinner is ready."))

    items = await queue.read(queue.uri_for(KITCHEN), KITCHEN)
    again = await queue.read(queue.uri_for(KITCHEN), KITCHEN)

    assert [item.text for item in items] == [
        "Smoke!",
        "The washing machine has finished.",
        "The dryer has finished.",
    ]
    assert all(item.tainted for item in items), "tainted unless the draft says otherwise"
    assert again == items, "reading removes nothing: a node re-reads until it has acknowledged"


async def test_another_clients_uri_or_a_guessed_one_opens_nothing(
    queue: AnnouncementQueue,
) -> None:
    await queue.enqueue(AnnouncementDraft(LOUNGE, "Dinner is ready."))

    with pytest.raises(OutboxAccessError):
        await queue.read(queue.uri_for(LOUNGE), KITCHEN)
    with pytest.raises(OutboxAccessError):
        await queue.read("house://outbox/guess", KITCHEN)


async def test_an_item_is_delivered_until_the_very_second_it_expires_and_never_after(
    queue: AnnouncementQueue, clock: FakeClock
) -> None:
    await queue.enqueue(AnnouncementDraft(KITCHEN, "Soon stale.", ttl_s=30))
    uri = queue.uri_for(KITCHEN)

    await clock.advance(29)
    assert [item.text for item in await queue.read(uri, KITCHEN)] == ["Soon stale."]
    await clock.advance(1)

    assert await queue.read(uri, KITCHEN) == ()


async def test_only_the_owner_can_acknowledge_and_only_once(queue: AnnouncementQueue) -> None:
    item = await queue.enqueue(AnnouncementDraft(KITCHEN, "Dinner is ready."))
    ack = OutboxAck(item.item_id, AckResult.SPOKEN)
    never_queued = OutboxAck(OutboxItemId("nope"), AckResult.SPOKEN)

    assert await queue.acknowledge(LOUNGE, ack) is None
    assert await queue.acknowledge(KITCHEN, never_queued) is None
    assert await queue.acknowledge(KITCHEN, ack) == item
    assert await queue.acknowledge(KITCHEN, ack) is None
    assert await queue.read(queue.uri_for(KITCHEN), KITCHEN) == ()


async def test_a_looping_automation_cannot_grow_the_queue_without_limit(
    queue: AnnouncementQueue, clock: FakeClock
) -> None:
    await queue.enqueue(AnnouncementDraft(KITCHEN, "Goes stale first.", ttl_s=30))
    for number in range(MAX_OUTBOX_DEPTH - 1):
        await queue.enqueue(AnnouncementDraft(KITCHEN, f"Message {number}."))

    with pytest.raises(OutboxFullError):
        await queue.enqueue(AnnouncementDraft(KITCHEN, "One too many."))
    await queue.enqueue(AnnouncementDraft(LOUNGE, "Another node has room."))
    await clock.advance(30)
    await queue.enqueue(AnnouncementDraft(KITCHEN, "An expired item no longer takes a place."))

    assert len(await queue.read(queue.uri_for(KITCHEN), KITCHEN)) == MAX_OUTBOX_DEPTH

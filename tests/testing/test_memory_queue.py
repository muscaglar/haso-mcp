"""The announcement queue double: ownership, order, expiry, depth and failure."""

from __future__ import annotations

import pytest

from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import (
    MAX_OUTBOX_DEPTH,
    AckResult,
    AnnouncementDraft,
    OutboxAck,
    OutboxPriority,
)
from haso_house.ports.announcements import AnnouncementQueue, OutboxAccessError, OutboxFullError
from haso_house.ports.stores import OutboxStoreError
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.memory_queue import InMemoryAnnouncementQueue

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
HOOKS = ClientId("house-automations")


def _queue() -> tuple[InMemoryAnnouncementQueue, FakeClock]:
    clock = FakeClock()
    return InMemoryAnnouncementQueue(clock, SequentialIdSource("item")), clock


async def test_a_node_reads_its_own_items_high_priority_first_then_oldest_first() -> None:
    queue, clock = _queue()
    port: AnnouncementQueue = queue
    await port.enqueue(AnnouncementDraft(KITCHEN, "The washing machine has finished."), HOOKS)
    await clock.advance(1)
    await port.enqueue(AnnouncementDraft(KITCHEN, "Smoke!", OutboxPriority.HIGH), HOOKS)
    await port.enqueue(AnnouncementDraft(LOUNGE, "Dinner is ready."), HOOKS)

    items = await port.read(port.uri_for(KITCHEN), KITCHEN)

    assert [item.text for item in items] == ["Smoke!", "The washing machine has finished."]
    assert all(item.tainted for item in items), "an automation templated the text"
    assert items[0].posted_by == HOOKS


async def test_another_clients_uri_or_a_guessed_one_opens_nothing() -> None:
    queue, _ = _queue()

    with pytest.raises(OutboxAccessError):
        await queue.read(queue.uri_for(LOUNGE), KITCHEN)
    with pytest.raises(OutboxAccessError):
        await queue.read("house://outbox/guess", KITCHEN)


async def test_an_expired_item_is_neither_delivered_nor_counted() -> None:
    queue, clock = _queue()
    await queue.enqueue(AnnouncementDraft(KITCHEN, "Soon stale.", ttl_s=30), HOOKS)

    await clock.advance(30)

    assert await queue.read(queue.uri_for(KITCHEN), KITCHEN) == ()


async def test_only_the_owner_can_acknowledge_and_only_once() -> None:
    queue, _ = _queue()
    item = await queue.enqueue(AnnouncementDraft(KITCHEN, "Dinner is ready."), HOOKS)
    ack = OutboxAck(item.item_id, AckResult.SPOKEN)

    assert await queue.acknowledge(LOUNGE, ack) is None
    assert (
        await queue.acknowledge(KITCHEN, OutboxAck(OutboxItemId("nope"), AckResult.SPOKEN)) is None
    )
    assert await queue.acknowledge(KITCHEN, ack) == item
    assert await queue.acknowledge(KITCHEN, ack) is None
    assert queue.acks == [ack]


async def test_a_looping_automation_cannot_grow_the_queue_without_limit() -> None:
    queue, _ = _queue()
    for number in range(MAX_OUTBOX_DEPTH):
        await queue.enqueue(AnnouncementDraft(KITCHEN, f"Message {number}."), HOOKS)

    with pytest.raises(OutboxFullError):
        await queue.enqueue(AnnouncementDraft(KITCHEN, "One too many."), HOOKS)
    await queue.enqueue(AnnouncementDraft(LOUNGE, "Another node has room."), HOOKS)


async def test_the_queue_can_be_told_to_fail_like_a_full_disk() -> None:
    queue, _ = _queue()
    item = await queue.enqueue(AnnouncementDraft(KITCHEN, "Dinner is ready."), HOOKS)
    queue.failing = True

    with pytest.raises(OutboxStoreError):
        await queue.enqueue(AnnouncementDraft(KITCHEN, "Lost."), HOOKS)
    with pytest.raises(OutboxStoreError):
        await queue.acknowledge(KITCHEN, OutboxAck(item.item_id, AckResult.SPOKEN))

"""The queue itself: order, expiry, the depth cap and the tainted stamp."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.outbox import MAX_OUTBOX_DEPTH, AckResult, OutboxAck, OutboxPriority
from haso_house.ports.announcements import AnnouncementQueue, OutboxFullError
from tests.outbox.builders import HOOKS, KITCHEN, LOUNGE, HeldStore, build_rig, draft, waiting


async def test_the_outbox_fits_the_announcement_queue_port() -> None:
    rig = build_rig()

    port: AnnouncementQueue = rig.outbox
    item = await port.enqueue(draft("Dinner is ready."), HOOKS)

    assert await port.read(port.uri_for(KITCHEN), KITCHEN) == (item,)


async def test_high_priority_comes_first_then_the_oldest() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("first normal"), HOOKS)
    await rig.clock.advance(1)
    await rig.outbox.enqueue(draft("first high", priority=OutboxPriority.HIGH), HOOKS)
    await rig.clock.advance(1)
    await rig.outbox.enqueue(draft("second normal"), HOOKS)
    await rig.clock.advance(1)
    await rig.outbox.enqueue(draft("second high", priority=OutboxPriority.HIGH), HOOKS)

    assert await waiting(rig) == ["first high", "second high", "first normal", "second normal"]


async def test_items_queued_in_the_same_instant_keep_the_order_they_arrived_in() -> None:
    rig = build_rig()
    for number in range(5):
        await rig.outbox.enqueue(draft(f"announcement {number}"), HOOKS)

    assert await waiting(rig) == [f"announcement {number}" for number in range(5)]


async def test_every_queued_item_is_stamped_tainted_and_remembers_who_posted_it() -> None:
    rig = build_rig()

    item = await rig.outbox.enqueue(draft("Dinner is ready.", ttl_s=120), HOOKS)

    assert item.tainted is True, "an automation templated the text; it is never ours"
    assert (item.client_id, item.posted_by) == (KITCHEN, HOOKS)
    assert item.created_at == rig.clock.now()
    assert (item.expires_at - item.created_at).total_seconds() == 120
    assert all(stored.tainted for stored in await rig.store.load())


async def test_an_item_past_its_expiry_is_neither_delivered_nor_counted_in_depth() -> None:
    rig = build_rig()
    for number in range(MAX_OUTBOX_DEPTH):
        await rig.outbox.enqueue(draft(f"soon stale {number}", ttl_s=30), HOOKS)

    await rig.clock.advance(29.5)
    assert len(await waiting(rig)) == MAX_OUTBOX_DEPTH
    await rig.clock.advance(0.5)

    assert await waiting(rig) == [], "expires_at itself is already too late"
    await rig.outbox.enqueue(draft("fresh"), HOOKS)
    assert await waiting(rig) == ["fresh"]


async def test_the_33rd_unexpired_item_is_refused_and_queues_nothing() -> None:
    rig = build_rig()
    for number in range(MAX_OUTBOX_DEPTH):
        await rig.outbox.enqueue(draft(f"announcement {number}"), HOOKS)

    with pytest.raises(OutboxFullError):
        await rig.outbox.enqueue(draft("one too many", priority=OutboxPriority.HIGH), HOOKS)

    assert MAX_OUTBOX_DEPTH == 32
    assert len(await waiting(rig)) == MAX_OUTBOX_DEPTH
    assert "one too many" not in await waiting(rig)
    assert len(await rig.store.load()) == MAX_OUTBOX_DEPTH, "nothing reached the disk either"


async def test_a_full_outbox_leaves_room_for_other_clients_and_expiry_frees_room() -> None:
    rig = build_rig()
    for number in range(MAX_OUTBOX_DEPTH):
        await rig.outbox.enqueue(draft(f"announcement {number}", ttl_s=60), HOOKS)

    await rig.outbox.enqueue(draft("Dinner is ready.", target=LOUNGE), HOOKS)
    assert await waiting(rig, LOUNGE) == ["Dinner is ready."]

    await rig.clock.advance(60)
    await rig.outbox.enqueue(draft("room again"), HOOKS)
    assert await waiting(rig) == ["room again"]


async def test_a_node_that_never_reads_does_not_make_the_store_grow() -> None:
    # Nobody polls for an unplugged node, so queueing has to do the housekeeping as well.
    rig = build_rig()

    for number in range(100):
        await rig.outbox.enqueue(draft(f"nobody is listening {number}", ttl_s=10), HOOKS)
        await rig.clock.advance(10)

    assert len(await rig.store.load()) == 1, "only the newest, which no sweep has seen yet"


async def test_two_enqueues_at_once_cannot_both_take_the_last_place() -> None:
    store = HeldStore()
    rig = build_rig(store)
    for number in range(MAX_OUTBOX_DEPTH - 1):
        await rig.outbox.enqueue(draft(f"announcement {number}"), HOOKS)

    store.gate.clear()
    racers = [asyncio.ensure_future(rig.outbox.enqueue(draft(f"racer {n}"), HOOKS)) for n in (1, 2)]
    await rig.clock.settle()
    store.gate.set()
    results = await asyncio.gather(*racers, return_exceptions=True)

    assert [type(result) for result in results].count(OutboxFullError) == 1
    assert len(await waiting(rig)) == MAX_OUTBOX_DEPTH


async def test_an_acknowledged_item_is_handed_back_once_and_then_gone() -> None:
    rig = build_rig()
    item = await rig.outbox.enqueue(draft("Dinner is ready."), HOOKS)
    ack = OutboxAck(item.item_id, AckResult.SPOKEN, answer="we are coming")

    assert await rig.outbox.acknowledge(KITCHEN, ack) == item
    assert await rig.outbox.acknowledge(KITCHEN, ack) is None
    assert await waiting(rig) == []
    assert await rig.store.load() == ()


async def test_a_late_acknowledgement_of_an_item_that_just_expired_is_still_accepted() -> None:
    # The node read it, spoke it, and the expiry passed while it was speaking.
    rig = build_rig()
    item = await rig.outbox.enqueue(draft("spoken in the nick of time", ttl_s=5), HOOKS)
    assert await waiting(rig) == ["spoken in the nick of time"]
    await rig.clock.advance(5)

    assert await rig.outbox.acknowledge(KITCHEN, OutboxAck(item.item_id, AckResult.SPOKEN)) == item

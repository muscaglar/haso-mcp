"""The queue: order, expiry, the depth cap, whose outbox it is, and what an operator sees of it."""

from __future__ import annotations

import asyncio
import hashlib
import re

import pytest

from haso_house.domain import (
    MAX_OUTBOX_DEPTH,
    OUTBOX_URI_PREFIX,
    AckResult,
    ClientId,
    OutboxAck,
    OutboxItemId,
    OutboxPriority,
)
from haso_house.outbox import MIN_URI_SECRET_BYTES, WeakUriSecretError
from haso_house.ports import (
    AnnouncementQueue,
    LogEvent,
    LogLevel,
    MetricName,
    OutboxAccessError,
    OutboxEvent,
    OutboxFullError,
)
from tests.outbox.rig import (
    KITCHEN,
    LOUNGE,
    URI_SECRET,
    HeldStore,
    Rig,
    build_rig,
    draft,
    waiting,
)

# ------------------------------------------------------------------------------------------------
# The queue itself: order, expiry, the depth cap and the tainted stamp.
# ------------------------------------------------------------------------------------------------


async def test_the_outbox_fits_the_announcement_queue_port() -> None:
    rig = build_rig()

    port: AnnouncementQueue = rig.outbox
    item = await port.enqueue(draft("Dinner is ready."))

    assert await port.read(port.uri_for(KITCHEN), KITCHEN) == (item,)


async def test_high_priority_comes_first_then_the_oldest() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("first normal"))
    await rig.clock.advance(1)
    await rig.outbox.enqueue(draft("first high", priority=OutboxPriority.HIGH))
    await rig.clock.advance(1)
    await rig.outbox.enqueue(draft("second normal"))
    await rig.clock.advance(1)
    await rig.outbox.enqueue(draft("second high", priority=OutboxPriority.HIGH))

    assert await waiting(rig) == ["first high", "second high", "first normal", "second normal"]


async def test_items_queued_in_the_same_instant_keep_the_order_they_arrived_in() -> None:
    rig = build_rig()
    for number in range(5):
        await rig.outbox.enqueue(draft(f"announcement {number}"))

    assert await waiting(rig) == [f"announcement {number}" for number in range(5)]


async def test_every_queued_item_is_stamped_tainted_and_remembers_who_posted_it() -> None:
    rig = build_rig()

    item = await rig.outbox.enqueue(draft("Dinner is ready.", ttl_s=120))

    assert item.tainted is True, "tainted unless the draft says the owner vouched for it"
    assert item.client_id == KITCHEN
    assert item.created_at == rig.clock.now()
    assert (item.expires_at - item.created_at).total_seconds() == 120
    assert all(stored.tainted for stored in await rig.store.load())


async def test_an_item_past_its_expiry_is_neither_delivered_nor_counted_in_depth() -> None:
    rig = build_rig()
    for number in range(MAX_OUTBOX_DEPTH):
        await rig.outbox.enqueue(draft(f"soon stale {number}", ttl_s=30))

    await rig.clock.advance(29.5)
    assert len(await waiting(rig)) == MAX_OUTBOX_DEPTH
    await rig.clock.advance(0.5)

    assert await waiting(rig) == [], "expires_at itself is already too late"
    await rig.outbox.enqueue(draft("fresh"))
    assert await waiting(rig) == ["fresh"]


async def test_the_33rd_unexpired_item_is_refused_and_queues_nothing() -> None:
    rig = build_rig()
    for number in range(MAX_OUTBOX_DEPTH):
        await rig.outbox.enqueue(draft(f"announcement {number}"))

    with pytest.raises(OutboxFullError):
        await rig.outbox.enqueue(draft("one too many", priority=OutboxPriority.HIGH))

    assert MAX_OUTBOX_DEPTH == 32
    assert len(await waiting(rig)) == MAX_OUTBOX_DEPTH
    assert "one too many" not in await waiting(rig)
    assert len(await rig.store.load()) == MAX_OUTBOX_DEPTH, "nothing reached the disk either"


async def test_a_full_outbox_leaves_room_for_other_clients_and_expiry_frees_room() -> None:
    rig = build_rig()
    for number in range(MAX_OUTBOX_DEPTH):
        await rig.outbox.enqueue(draft(f"announcement {number}", ttl_s=60))

    await rig.outbox.enqueue(draft("Dinner is ready.", target=LOUNGE))
    assert await waiting(rig, LOUNGE) == ["Dinner is ready."]

    await rig.clock.advance(60)
    await rig.outbox.enqueue(draft("room again"))
    assert await waiting(rig) == ["room again"]


async def test_a_node_that_never_reads_does_not_make_the_store_grow() -> None:
    # Nobody polls for an unplugged node, so queueing has to do the housekeeping as well.
    rig = build_rig()

    for number in range(100):
        await rig.outbox.enqueue(draft(f"nobody is listening {number}", ttl_s=10))
        await rig.clock.advance(10)

    assert len(await rig.store.load()) == 1, "only the newest, which no sweep has seen yet"


async def test_two_enqueues_at_once_cannot_both_take_the_last_place() -> None:
    store = HeldStore()
    rig = build_rig(store)
    for number in range(MAX_OUTBOX_DEPTH - 1):
        await rig.outbox.enqueue(draft(f"announcement {number}"))

    store.gate.clear()
    racers = [asyncio.ensure_future(rig.outbox.enqueue(draft(f"racer {n}"))) for n in (1, 2)]
    await rig.clock.settle()
    store.gate.set()
    results = await asyncio.gather(*racers, return_exceptions=True)

    assert [type(result) for result in results].count(OutboxFullError) == 1
    assert len(await waiting(rig)) == MAX_OUTBOX_DEPTH


async def test_an_acknowledged_item_is_handed_back_once_and_then_gone() -> None:
    rig = build_rig()
    item = await rig.outbox.enqueue(draft("Dinner is ready."))
    ack = OutboxAck(item.item_id, AckResult.SPOKEN, answer="we are coming")

    assert await rig.outbox.acknowledge(KITCHEN, ack) == item
    assert await rig.outbox.acknowledge(KITCHEN, ack) is None
    assert await waiting(rig) == []
    assert await rig.store.load() == ()


async def test_a_late_acknowledgement_of_an_item_that_just_expired_is_still_accepted() -> None:
    # The node read it, spoke it, and the expiry passed while it was speaking.
    rig = build_rig()
    item = await rig.outbox.enqueue(draft("spoken in the nick of time", ttl_s=5))
    assert await waiting(rig) == ["spoken in the nick of time"]
    await rig.clock.advance(5)

    assert await rig.outbox.acknowledge(KITCHEN, OutboxAck(item.item_id, AckResult.SPOKEN)) == item


# ------------------------------------------------------------------------------------------------
# Whose outbox it is: the URI, and every way of reaching for somebody else's items.
#
# Each test here guards a security rule and goes red when that rule is removed.
# ------------------------------------------------------------------------------------------------


def test_a_uri_is_the_prefix_and_a_token_that_says_nothing_about_the_client() -> None:
    outbox = build_rig().outbox

    uri = outbox.uri_for(KITCHEN)

    assert re.fullmatch(re.escape(OUTBOX_URI_PREFIX) + r"[0-9a-f]{64}", uri)
    assert "kitchen" not in uri
    assert uri == outbox.uri_for(KITCHEN), "stable for the life of the process"
    assert uri != outbox.uri_for(LOUNGE)


def test_the_uri_is_derived_from_the_secret_and_the_client_id() -> None:
    uri = build_rig().outbox.uri_for(KITCHEN)
    after_a_restart_with_the_same_secret = build_rig().outbox.uri_for(KITCHEN)
    under_another_secret = build_rig(uri_secret=b"another-process-another-secret!!").outbox

    assert uri == after_a_restart_with_the_same_secret
    assert uri != under_another_secret.uri_for(KITCHEN), "or anybody could compute the token"
    assert uri != build_rig().outbox.uri_for(LOUNGE)
    token = uri.removeprefix(OUTBOX_URI_PREFIX)
    assert token != hashlib.sha256(KITCHEN.encode()).hexdigest()
    assert URI_SECRET.hex() not in uri


@pytest.mark.parametrize("length", [0, 1, MIN_URI_SECRET_BYTES - 1])
def test_a_secret_too_short_to_be_unguessable_is_refused(length: int) -> None:
    with pytest.raises(WeakUriSecretError):
        build_rig(uri_secret=b"x" * length)

    assert build_rig(uri_secret=b"x" * MIN_URI_SECRET_BYTES).outbox.uri_for(KITCHEN)


async def test_another_clients_uri_opens_nothing_in_either_direction() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("The kitchen's business."))

    with pytest.raises(OutboxAccessError):
        await rig.outbox.read(rig.outbox.uri_for(KITCHEN), LOUNGE)
    with pytest.raises(OutboxAccessError):
        await rig.outbox.read(rig.outbox.uri_for(LOUNGE), KITCHEN)

    assert rig.telemetry.events_named(LogEvent.OUTBOX_DELIVERED) == []
    assert await waiting(rig) == ["The kitchen's business."]


@pytest.mark.parametrize(
    "uri",
    [
        "",
        "kitchen-node",
        OUTBOX_URI_PREFIX,
        OUTBOX_URI_PREFIX + "guess",
        OUTBOX_URI_PREFIX + "0" * 64,
        OUTBOX_URI_PREFIX + "test-kitchen-node",
        OUTBOX_URI_PREFIX + "kitchen-node",
        "house://outbox",
        "house://persona",
        OUTBOX_URI_PREFIX + "caf\u00e9",
        OUTBOX_URI_PREFIX + "\ud800",
        "\x00",
    ],
)
async def test_a_guessed_or_malformed_uri_opens_nothing(uri: str) -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Not for strangers."))

    with pytest.raises(OutboxAccessError):
        await rig.outbox.read(uri, KITCHEN)


async def test_a_near_miss_of_the_right_uri_opens_nothing() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Not for strangers."))
    right = rig.outbox.uri_for(KITCHEN)
    near_misses = [right.upper(), right + "/", " " + right, right[:-1], right + "0"]
    near_misses.append(right.removeprefix(OUTBOX_URI_PREFIX))

    for uri in near_misses:
        with pytest.raises(OutboxAccessError):
            await rig.outbox.read(uri, KITCHEN)
    assert [item.text for item in await rig.outbox.read(right, KITCHEN)] == ["Not for strangers."]


async def test_every_refusal_looks_the_same() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Not for strangers."))
    attempts = (rig.outbox.uri_for(LOUNGE), OUTBOX_URI_PREFIX + "guess", "", "\ud800")

    messages: set[str] = set()
    for uri in attempts:
        with pytest.raises(OutboxAccessError) as refusal:
            await rig.outbox.read(uri, KITCHEN)
        messages.add(str(refusal.value))

    assert len(messages) == 1, "a refusal must not say whether the outbox exists"


async def test_a_reader_is_only_ever_given_its_own_items() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("for the kitchen"))
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE))

    assert await waiting(rig, KITCHEN) == ["for the kitchen"]
    assert await waiting(rig, LOUNGE) == ["for the lounge"]
    assert await waiting(rig, ClientId("study-node")) == []


async def test_acknowledging_another_clients_item_returns_none_and_changes_nothing() -> None:
    rig = build_rig()
    item = await rig.outbox.enqueue(draft("The kitchen's business."))
    ack = OutboxAck(item.item_id, AckResult.SPOKEN)

    assert await rig.outbox.acknowledge(LOUNGE, ack) is None
    assert await rig.outbox.acknowledge(ClientId("nobody-node"), ack) is None

    assert rig.telemetry.events_named(LogEvent.OUTBOX_ACKED) == []
    assert await rig.store.load() == (item,)
    assert await waiting(rig) == ["The kitchen's business."]
    assert await rig.outbox.acknowledge(KITCHEN, ack) == item


async def test_acknowledging_an_item_nobody_has_returns_none() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Dinner is ready."))

    ack = OutboxAck(OutboxItemId("no-such-item"), AckResult.SKIPPED)

    assert await rig.outbox.acknowledge(KITCHEN, ack) is None
    assert await waiting(rig) == ["Dinner is ready."]


# ------------------------------------------------------------------------------------------------
# What an operator sees of the outbox: four log events, one counter, one gauge.
# ------------------------------------------------------------------------------------------------


def _fields(rig: Rig, event: LogEvent) -> list[dict[str, object]]:
    recorded = rig.telemetry.events_named(event)
    assert all(line.level is LogLevel.INFO for line in recorded)
    return [dict(line.fields) for line in recorded]


def _items(rig: Rig, event: OutboxEvent) -> float:
    return rig.telemetry.total(MetricName.OUTBOX_ITEMS, event=event)


def _depth(rig: Rig, client_id: str) -> float | None:
    return rig.telemetry.last(MetricName.OUTBOX_DEPTH, client_id=client_id)


async def test_queueing_is_logged_counted_and_moves_the_targets_depth() -> None:
    rig = build_rig()

    with rig.telemetry.bound(client_id=KITCHEN):
        await rig.outbox.enqueue(draft("Smoke!", priority=OutboxPriority.HIGH, ttl_s=90))
    await rig.outbox.enqueue(draft("Dinner is ready."))

    assert _fields(rig, LogEvent.OUTBOX_QUEUED) == [
        {"priority": OutboxPriority.HIGH, "tainted": True, "ttl_s": 90},
        {"priority": OutboxPriority.NORMAL, "tainted": True, "ttl_s": 300.0},
    ]
    assert rig.telemetry.events[0].context == {"client_id": KITCHEN}, "bound once, never re-passed"
    assert _items(rig, OutboxEvent.QUEUED) == 2
    assert _depth(rig, KITCHEN) == 2
    assert _depth(rig, LOUNGE) is None, "the depth is the TARGET's alone"


async def test_a_node_is_given_its_items_again_until_it_acknowledges_and_each_counts_once() -> None:
    # A node that crashed before it spoke, or polls while it is still talking, asks again: what
    # it has not acknowledged must come again, or "Smoke in the kitchen!" is lost with its reboot.
    rig = build_rig()
    first = await rig.outbox.enqueue(draft("first"))
    await rig.outbox.enqueue(draft("second"))

    polls = [await waiting(rig), await waiting(rig)]
    await rig.outbox.acknowledge(KITCHEN, OutboxAck(first.item_id, AckResult.SPOKEN))
    await rig.outbox.enqueue(draft("third"))
    polls += [await waiting(rig), await waiting(rig)]

    assert polls == [["first", "second"]] * 2 + [["second", "third"]] * 2
    assert _fields(rig, LogEvent.OUTBOX_DELIVERED) == [
        {"items": 2, "tainted": True},
        {"items": 1, "tainted": True},
    ], "delivered is counted when an item is FIRST handed over, however often the node polls"
    assert _items(rig, OutboxEvent.DELIVERED) == 3


async def test_an_empty_poll_is_not_a_delivery() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE))

    assert await waiting(rig, KITCHEN) == []

    assert _fields(rig, LogEvent.OUTBOX_DELIVERED) == []
    assert _items(rig, OutboxEvent.DELIVERED) == 0


async def test_an_acknowledgement_is_logged_with_its_result_and_lowers_the_depth() -> None:
    rig = build_rig()
    first = await rig.outbox.enqueue(draft("first"))
    second = await rig.outbox.enqueue(draft("second"))

    await rig.outbox.acknowledge(KITCHEN, OutboxAck(first.item_id, AckResult.SPOKEN))
    await rig.outbox.acknowledge(KITCHEN, OutboxAck(second.item_id, AckResult.FAILED))

    assert _fields(rig, LogEvent.OUTBOX_ACKED) == [
        {"result": AckResult.SPOKEN},
        {"result": AckResult.FAILED},
    ]
    assert _items(rig, OutboxEvent.ACKED) == 2
    assert _depth(rig, KITCHEN) == 0


async def test_expiry_is_logged_once_with_a_count_and_brings_the_depth_back() -> None:
    rig = build_rig()
    for number in range(3):
        await rig.outbox.enqueue(draft(f"soon stale {number}", ttl_s=30))
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE, ttl_s=30))
    await rig.outbox.enqueue(draft("long lived", ttl_s=3600))
    await rig.clock.advance(30)

    await waiting(rig, LOUNGE)
    await waiting(rig, LOUNGE)

    assert _fields(rig, LogEvent.OUTBOX_EXPIRED) == [{"items": 4}]
    assert _items(rig, OutboxEvent.EXPIRED) == 4
    assert (_depth(rig, KITCHEN), _depth(rig, LOUNGE)) == (1, 0)


async def test_expiry_is_housekeeping_and_does_not_borrow_the_identifiers_of_whoever_found_it() -> (
    None
):
    rig = build_rig()
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE, ttl_s=30))
    await rig.clock.advance(30)

    with rig.telemetry.bound(client_id=KITCHEN, request_id="req-kitchen-poll"):
        await waiting(rig, KITCHEN)

    (line,) = rig.telemetry.events_named(LogEvent.OUTBOX_EXPIRED)
    assert dict(line.context) == {}, "the kitchen's poll found it; it was never the kitchen's"


async def test_an_item_delivered_again_after_a_restart_counts_for_the_new_process() -> None:
    first = build_rig()
    await first.outbox.enqueue(draft("read, never acknowledged"))
    await first.outbox.enqueue(draft("expired while down", ttl_s=5))
    await first.outbox.enqueue(draft("for the lounge", target=LOUNGE))
    await waiting(first)
    await first.clock.advance(5)

    second = build_rig(first.store, first.clock)
    await second.outbox.load()
    await waiting(second)

    assert (_depth(second, KITCHEN), _depth(second, LOUNGE)) == (1, 1), "load reports every depth"
    assert _fields(second, LogEvent.OUTBOX_EXPIRED) == [{"items": 1}]
    assert _fields(second, LogEvent.OUTBOX_DELIVERED) == [{"items": 1, "tainted": True}]

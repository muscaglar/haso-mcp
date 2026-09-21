"""What an operator sees of the outbox: four log events, one counter, one gauge."""

from __future__ import annotations

from haso_house.domain.outbox import AckResult, OutboxAck, OutboxPriority
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import OutboxEvent
from haso_house.ports.telemetry_metrics import MetricName
from tests.outbox.builders import HOOKS, KITCHEN, LOUNGE, Rig, build_rig, draft, waiting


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

    with rig.telemetry.bound(client_id=HOOKS):
        await rig.outbox.enqueue(draft("Smoke!", priority=OutboxPriority.HIGH, ttl_s=90), HOOKS)
    await rig.outbox.enqueue(draft("Dinner is ready."), HOOKS)

    assert _fields(rig, LogEvent.OUTBOX_QUEUED) == [
        {"priority": OutboxPriority.HIGH, "tainted": True, "ttl_s": 90},
        {"priority": OutboxPriority.NORMAL, "tainted": True, "ttl_s": 300.0},
    ]
    assert rig.telemetry.events[0].context == {"client_id": HOOKS}, "bound once, never re-passed"
    assert _items(rig, OutboxEvent.QUEUED) == 2
    assert _depth(rig, KITCHEN) == 2, "the depth is the TARGET's, not the automation's"
    assert _depth(rig, HOOKS) is None


async def test_an_item_counts_as_delivered_once_however_often_the_node_polls() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("first"), HOOKS)
    await rig.outbox.enqueue(draft("second"), HOOKS)

    await waiting(rig)
    await waiting(rig)
    await rig.outbox.enqueue(draft("third"), HOOKS)
    await waiting(rig)

    assert _fields(rig, LogEvent.OUTBOX_DELIVERED) == [
        {"items": 2, "tainted": True},
        {"items": 1, "tainted": True},
    ]
    assert _items(rig, OutboxEvent.DELIVERED) == 3


async def test_an_empty_poll_is_not_a_delivery() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE), HOOKS)

    assert await waiting(rig, KITCHEN) == []

    assert _fields(rig, LogEvent.OUTBOX_DELIVERED) == []
    assert _items(rig, OutboxEvent.DELIVERED) == 0


async def test_an_acknowledgement_is_logged_with_its_result_and_lowers_the_depth() -> None:
    rig = build_rig()
    first = await rig.outbox.enqueue(draft("first"), HOOKS)
    second = await rig.outbox.enqueue(draft("second"), HOOKS)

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
        await rig.outbox.enqueue(draft(f"soon stale {number}", ttl_s=30), HOOKS)
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE, ttl_s=30), HOOKS)
    await rig.outbox.enqueue(draft("long lived", ttl_s=3600), HOOKS)
    await rig.clock.advance(30)

    await waiting(rig, LOUNGE)
    await waiting(rig, LOUNGE)

    assert _fields(rig, LogEvent.OUTBOX_EXPIRED) == [{"items": 4}]
    assert _items(rig, OutboxEvent.EXPIRED) == 4
    assert (_depth(rig, KITCHEN), _depth(rig, LOUNGE)) == (1, 0)


async def test_an_item_delivered_again_after_a_restart_counts_for_the_new_process() -> None:
    first = build_rig()
    await first.outbox.enqueue(draft("read, never acknowledged"), HOOKS)
    await first.outbox.enqueue(draft("expired while down", ttl_s=5), HOOKS)
    await first.outbox.enqueue(draft("for the lounge", target=LOUNGE), HOOKS)
    await waiting(first)
    await first.clock.advance(5)

    second = build_rig(first.store, first.clock)
    await second.outbox.load()
    await waiting(second)

    assert (_depth(second, KITCHEN), _depth(second, LOUNGE)) == (1, 1), "load reports every depth"
    assert _fields(second, LogEvent.OUTBOX_EXPIRED) == [{"items": 1}]
    assert _fields(second, LogEvent.OUTBOX_DELIVERED) == [{"items": 1, "tainted": True}]

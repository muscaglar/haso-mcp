"""When the store fails, hangs, or the caller goes away: nothing is half done, nothing is silent.

These tests are about the QUEUE: what it does with its memory, its lock and its time limit. What
the real store does with a write whose caller has gone is in `test_jsonl_abandoned.py`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from haso_house.domain.outbox import AckResult, OutboxAck
from haso_house.outbox import STORE_TIMEOUT_S, JsonlOutboxStore
from haso_house.ports.stores import OutboxStoreError
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import StoreOperation
from haso_house.testing.memory_stores import InMemoryOutboxStore
from tests.outbox.builders import HOOKS, KITCHEN, HeldStore, Rig, build_rig, draft, waiting


def _store_failures(rig: Rig) -> list[tuple[object, object]]:
    failures = rig.telemetry.events_named(LogEvent.OUTBOX_STORE_FAILED)
    assert all(failure.level is LogLevel.ERROR for failure in failures)
    return [(failure.fields["operation"], failure.fields["error_type"]) for failure in failures]


async def test_a_store_failure_on_enqueue_queues_nothing() -> None:
    store = InMemoryOutboxStore()
    rig = build_rig(store)
    store.failing = True

    with pytest.raises(OutboxStoreError):
        await rig.outbox.enqueue(draft("never stored, never spoken"), HOOKS)

    store.failing = False
    assert await waiting(rig) == []
    assert await store.load() == ()
    assert rig.telemetry.events_named(LogEvent.OUTBOX_QUEUED) == []
    assert _store_failures(rig) == [(StoreOperation.PUT, "OutboxStoreError")]


async def test_a_store_failure_on_acknowledge_keeps_the_item_waiting() -> None:
    store = InMemoryOutboxStore()
    rig = build_rig(store)
    item = await rig.outbox.enqueue(draft("Dinner is ready."), HOOKS)
    ack = OutboxAck(item.item_id, AckResult.SPOKEN)
    store.failing = True

    with pytest.raises(OutboxStoreError):
        await rig.outbox.acknowledge(KITCHEN, ack)

    store.failing = False
    assert rig.telemetry.events_named(LogEvent.OUTBOX_ACKED) == []
    assert _store_failures(rig) == [(StoreOperation.DISCARD, "OutboxStoreError")]
    assert await waiting(rig) == ["Dinner is ready."]
    assert await rig.outbox.acknowledge(KITCHEN, ack) == item, "the node can simply try again"


async def test_a_store_that_cannot_be_read_fails_the_load_loudly() -> None:
    store = InMemoryOutboxStore()
    rig = build_rig(store)
    store.failing = True

    with pytest.raises(OutboxStoreError):
        await rig.outbox.load()

    assert _store_failures(rig) == [(StoreOperation.LOAD, "OutboxStoreError")]


async def test_an_expired_item_the_store_cannot_forget_stays_invisible_until_it_can() -> None:
    store = InMemoryOutboxStore()
    rig = build_rig(store)
    for number in range(3):
        await rig.outbox.enqueue(draft(f"soon stale {number}", ttl_s=30), HOOKS)
    await rig.clock.advance(30)
    store.failing = True

    assert await waiting(rig) == [], "a read never fails because housekeeping did"
    assert await waiting(rig) == []

    assert _store_failures(rig) == [(StoreOperation.DISCARD, "OutboxStoreError")] * 2, (
        "one attempt a sweep: a broken disk is not hammered once for every expired item"
    )
    assert rig.telemetry.events_named(LogEvent.OUTBOX_EXPIRED) == []

    store.failing = False
    assert await waiting(rig) == []
    assert [e.fields["items"] for e in rig.telemetry.events_named(LogEvent.OUTBOX_EXPIRED)] == [3]
    assert await store.load() == ()


async def test_a_store_that_hangs_is_given_up_on_and_the_queue_holds_nothing() -> None:
    store = HeldStore()
    rig = build_rig(store)
    store.gate.clear()

    attempt = asyncio.ensure_future(rig.outbox.enqueue(draft("the disk is dying"), HOOKS))
    try:
        await rig.clock.advance(STORE_TIMEOUT_S - 0.1)
        assert not attempt.done()
        await rig.clock.advance(0.1)
        assert attempt.done(), "the wait for the store has a limit"
    finally:
        attempt.cancel()

    with pytest.raises(OutboxStoreError) as failure:
        await attempt
    assert isinstance(failure.value.__cause__, TimeoutError)
    assert _store_failures(rig) == [(StoreOperation.PUT, "TimeoutError")]
    store.gate.set()
    await rig.clock.settle()
    assert await waiting(rig) == [], "whatever the store does later, the queue took nothing"
    assert rig.clock.sleepers == 0, "and the time limit left no timer behind"
    await rig.outbox.enqueue(draft("the disk is back"), HOOKS)
    assert await waiting(rig) == ["the disk is back"], "nor did it leave the queue locked"


async def test_a_cancelled_enqueue_queues_nothing_and_does_not_jam_the_queue() -> None:
    store = HeldStore()
    rig = build_rig(store)
    store.gate.clear()
    attempt = asyncio.ensure_future(rig.outbox.enqueue(draft("the caller hung up"), HOOKS))
    await rig.clock.settle()

    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    store.gate.set()
    await rig.clock.settle()

    assert await waiting(rig) == []
    assert rig.clock.sleepers == 0, "the time limit of the abandoned write was cleaned up"
    assert rig.telemetry.events_named(LogEvent.OUTBOX_STORE_FAILED) == [], "hanging up is normal"
    await rig.outbox.enqueue(draft("the next caller is served"), HOOKS)
    assert await waiting(rig) == ["the next caller is served"]


async def test_the_failure_is_named_after_its_cause_not_its_message(tmp_path: Path) -> None:
    rig = build_rig(JsonlOutboxStore(tmp_path / "no-such-directory" / "outbox.jsonl"))

    with pytest.raises(OutboxStoreError):
        await rig.outbox.enqueue(draft("Dinner is ready."), HOOKS)

    assert _store_failures(rig) == [(StoreOperation.PUT, "FileNotFoundError")]


async def test_announcement_text_ids_uris_and_answers_never_reach_telemetry_or_an_error(
    tmp_path: Path,
) -> None:
    words = "the spare key is under the blue flowerpot"
    answer = "tell nobody"
    rig = build_rig(JsonlOutboxStore(tmp_path / "outbox.jsonl"), id_prefix="announcement-id")
    with rig.telemetry.bound(client_id=HOOKS):
        spoken = await rig.outbox.enqueue(draft(words), HOOKS)
        await rig.outbox.enqueue(draft(words + " (again)", ttl_s=10), HOOKS)
    uri = rig.outbox.uri_for(KITCHEN)
    with rig.telemetry.bound(client_id=KITCHEN):
        await rig.outbox.read(uri, KITCHEN)
        await rig.outbox.acknowledge(KITCHEN, OutboxAck(spoken.item_id, AckResult.SPOKEN, answer))
        await rig.clock.advance(10)
        await rig.outbox.read(uri, KITCHEN)
    broken = build_rig(JsonlOutboxStore(tmp_path / "missing" / "outbox.jsonl"))
    with pytest.raises(OutboxStoreError) as failure:
        await broken.outbox.enqueue(draft(words), HOOKS)

    emitted = repr(
        [rig.telemetry.events, rig.telemetry.metrics, broken.telemetry.events, failure.value]
    )
    assert {event.event for event in rig.telemetry.events} == {
        LogEvent.OUTBOX_QUEUED,
        LogEvent.OUTBOX_DELIVERED,
        LogEvent.OUTBOX_ACKED,
        LogEvent.OUTBOX_EXPIRED,
    }
    for private in (words, "flowerpot", answer, spoken.item_id, uri, uri.rsplit("/", 1)[1]):
        assert private not in emitted

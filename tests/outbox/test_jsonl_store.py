"""The JSON-lines store as a store: it keeps, forgets, stays private and fails loudly."""

from __future__ import annotations

import asyncio
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import AckResult, OutboxAck, OutboxPriority
from haso_house.outbox import JsonlOutboxStore
from haso_house.ports.stores import OutboxStore, OutboxStoreError
from tests.outbox.builders import (
    HOOKS,
    KITCHEN,
    LOUNGE,
    build_rig,
    draft,
    records_in,
    stored_item,
    waiting,
)


async def test_items_survive_a_restart_exactly_and_in_the_order_they_were_put(
    tmp_path: Path,
) -> None:
    path = tmp_path / "outbox.jsonl"
    store: OutboxStore = JsonlOutboxStore(path)
    awkward = stored_item("item-2", 'Line one\nline "two" \\ caf\u00e9 \u2028 \U0001f50a')
    urgent = replace(stored_item("item-3"), priority=OutboxPriority.HIGH, client_id=LOUNGE)
    for item in (stored_item("item-1"), awkward, urgent):
        await store.put(item)

    assert await JsonlOutboxStore(path).load() == (stored_item("item-1"), awkward, urgent)
    assert len(records_in(path)) == 3, "one record is exactly one line, whatever the text holds"


async def test_a_discarded_item_never_comes_back_and_an_unknown_id_is_not_an_error(
    tmp_path: Path,
) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    await store.put(stored_item("item-2"))

    await store.discard(OutboxItemId("item-1"))
    await store.discard(OutboxItemId("never-existed"))

    assert await store.load() == (stored_item("item-2"),)
    assert await JsonlOutboxStore(path).load() == (stored_item("item-2"),)


async def test_a_missing_file_is_an_empty_outbox(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"

    assert await JsonlOutboxStore(path).load() == ()
    assert not path.exists(), "reading creates nothing"


async def test_the_real_outbox_survives_a_restart_on_disk(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    first = build_rig(JsonlOutboxStore(path))
    spoken = await first.outbox.enqueue(draft("spoken"), HOOKS)
    await first.outbox.enqueue(draft("short lived", ttl_s=10), HOOKS)
    await first.outbox.enqueue(draft("still waiting"), HOOKS)
    await first.outbox.enqueue(draft("urgent", priority=OutboxPriority.HIGH), HOOKS)
    await first.outbox.acknowledge(KITCHEN, OutboxAck(spoken.item_id, AckResult.SPOKEN))
    await first.clock.advance(10)

    second = build_rig(JsonlOutboxStore(path), first.clock)
    await second.outbox.load()

    assert await waiting(second) == ["urgent", "still waiting"]
    assert [item.text for item in await JsonlOutboxStore(path).load()] == [
        "still waiting",
        "urgent",
    ], "what expired while the server was down was forgotten on disk as well"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
async def test_the_file_is_private_to_its_owner_also_after_a_rewrite(tmp_path: Path) -> None:
    # Announcement text is written nowhere else, so the file that holds it is not for others.
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    previous = os.umask(0)
    try:
        await store.put(stored_item("item-1"))
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        await store.discard(OutboxItemId("item-1"))
        await store.load()
    finally:
        os.umask(previous)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_a_path_that_cannot_be_written_or_read_raises_the_store_error(
    tmp_path: Path,
) -> None:
    secret_words = "the spare key is under the blue flowerpot"
    unwritable = JsonlOutboxStore(tmp_path / "no-such-directory" / "outbox.jsonl")
    unreadable = JsonlOutboxStore(tmp_path)

    with pytest.raises(OutboxStoreError) as on_put:
        await unwritable.put(stored_item("item-1", secret_words))
    with pytest.raises(OutboxStoreError):
        await unwritable.discard(OutboxItemId("item-1"))
    with pytest.raises(OutboxStoreError) as on_load:
        await unreadable.load()

    assert isinstance(on_put.value.__cause__, FileNotFoundError)
    assert isinstance(on_load.value.__cause__, OSError)
    assert secret_words not in str(on_put.value)


async def test_writes_made_at_the_same_time_do_not_interleave(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    items = [stored_item(f"item-{number}", "x" * 300) for number in range(40)]

    await asyncio.gather(*(store.put(item) for item in items))
    await asyncio.gather(*(store.discard(item.item_id) for item in items[:20]))

    loaded = await store.load()
    assert store.unreadable_lines == 0
    assert {item.item_id for item in loaded} == {item.item_id for item in items[20:]}
    assert all(item.client_id == ClientId("kitchen-node") for item in loaded)

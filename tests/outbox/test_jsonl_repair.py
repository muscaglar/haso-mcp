"""A damaged JSON-lines file: what a crash or a bad card leaves is survived, counted and kept."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from haso_house.domain.ids import OutboxItemId
from haso_house.outbox import JsonlOutboxStore
from tests.outbox.builders import stored_item

TORN = b'\n{"op":"put","item":{"item_id":"torn","te'


def _put_record(**changes: object) -> bytes:
    fields: dict[str, object] = {
        "item_id": "handwritten",
        "client_id": "kitchen-node",
        "text": "Dinner is ready.",
        "priority": "normal",
        "created_at": "2026-03-02T08:00:00+00:00",
        "expires_at": "2026-03-02T08:05:00+00:00",
        "tainted": True,
        "posted_by": "house-automations",
    }
    fields.update(changes)
    kept = {name: value for name, value in fields.items() if value is not None}
    return b"\n" + json.dumps({"op": "put", "item": kept}).encode()


async def test_a_line_torn_by_a_crash_does_not_swallow_the_record_after_it(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("before-the-crash"))
    with path.open("ab") as handle:
        handle.write(TORN)

    await store.put(stored_item("after-the-crash"))

    assert await store.load() == (stored_item("before-the-crash"), stored_item("after-the-crash"))
    assert store.unreadable_lines == 1


@pytest.mark.parametrize(
    "line",
    [
        b"\nnot json at all",
        b'\n["a", "list"]',
        b'\n"a string"',
        b"\n42",
        b'\n{"no": "op"}',
        b'\n{"op": "shred", "item_id": "item-1"}',
        b'\n{"op": "put"}',
        b'\n{"op": "put", "item": ["not", "an", "object"]}',
        b'\n{"op": "discard", "item_id": ["item-1"]}',
        b'\n{"op": "discard", "item_id": 1}',
        b'\n{"op": "put", "item": {"text": "\xff\xfe"}}',
        pytest.param(b"\n" + b"[" * 200_000, id="brackets nested deeper than the parser goes"),
        _put_record(item_id=None),
        _put_record(item_id=""),
        _put_record(client_id=7),
        _put_record(text=None),
        _put_record(priority="shouted"),
        _put_record(priority=None),
        _put_record(created_at="2026-03-02T08:00:00"),
        _put_record(expires_at="next tuesday"),
        _put_record(expires_at=1772438400),
        _put_record(posted_by=None),
    ],
)
async def test_a_line_that_cannot_be_read_is_skipped_and_counted_never_fatal(
    tmp_path: Path, line: bytes
) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    with path.open("ab") as handle:
        handle.write(line)
    await store.put(stored_item("item-2"))

    assert await store.load() == (stored_item("item-1"), stored_item("item-2"))
    assert store.unreadable_lines == 1
    assert await store.load() == (stored_item("item-1"), stored_item("item-2"))
    assert store.unreadable_lines == 0, "the first load rewrote the file without the bad line"


async def test_a_missing_or_mangled_tainted_flag_reads_as_tainted(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    lines = [
        _put_record(item_id="no-flag", tainted=None),
        _put_record(item_id="mangled", tainted="no"),
        _put_record(item_id="zero", tainted=0),
        _put_record(item_id="explicitly-clean", tainted=False),
    ]
    path.write_bytes(b"".join(lines))

    loaded = {item.item_id: item.tainted for item in await JsonlOutboxStore(path).load()}

    assert loaded == {"no-flag": True, "mangled": True, "zero": True, "explicitly-clean": False}


async def _damaged_store(path: Path) -> JsonlOutboxStore:
    """Return a store whose file holds one good item and one torn line."""
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    with path.open("ab") as handle:
        handle.write(TORN)
    return store


async def test_a_damaged_file_is_kept_beside_the_repaired_one(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = await _damaged_store(path)
    original = path.read_bytes()

    assert await store.load() == (stored_item("item-1"),)

    assert path.with_name("outbox.jsonl.damaged").read_bytes() == original, "the evidence"
    assert TORN not in path.read_bytes(), "the repair"
    assert (store.unreadable_lines, store.compaction_failed) == (1, False)


async def test_the_newest_damage_replaces_the_older_copy(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = await _damaged_store(path)
    await store.load()
    with path.open("ab") as handle:
        handle.write(b"\nscribbled over by a bad card")
    second_damage = path.read_bytes()

    await store.load()

    assert path.with_name("outbox.jsonl.damaged").read_bytes() == second_damage, (
        "one copy, overwritten: evidence must not grow without bound either"
    )


async def test_dead_lines_alone_are_not_damage(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    await store.discard(OutboxItemId("item-1"))

    await store.load()

    assert not path.with_name("outbox.jsonl.damaged").exists()


async def test_damage_whose_copy_cannot_be_saved_is_left_where_it_is(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = await _damaged_store(path)
    original = path.read_bytes()
    path.with_name("outbox.jsonl.damaged").mkdir()

    assert await store.load() == (stored_item("item-1"),), "the load itself does not fail"

    assert path.read_bytes() == original, "no copy, no repair: the evidence is not erased"
    assert (store.unreadable_lines, store.compaction_failed) == (1, True)
    path.with_name("outbox.jsonl.damaged").rmdir()
    await store.load()
    assert store.compaction_failed is False
    assert TORN not in path.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
async def test_the_damaged_copy_is_private_to_its_owner(tmp_path: Path) -> None:
    # It holds the same announcement text as the file it was copied from.
    path = tmp_path / "outbox.jsonl"
    store = await _damaged_store(path)
    previous = os.umask(0)
    try:
        await store.load()
    finally:
        os.umask(previous)

    assert stat.S_IMODE(path.with_name("outbox.jsonl.damaged").stat().st_mode) == 0o600

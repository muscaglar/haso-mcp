"""What a crash, a bad card or a caller that left does to the JSON-lines file, and the recovery."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from haso_house.domain import OutboxItemId
from haso_house.outbox import STORE_TIMEOUT_S, JsonlOutboxStore
from haso_house.ports import LogEvent, OutboxStoreError
from haso_house.testing import FakeClock
from tests.outbox.rig import HOOKS, build_rig, draft, stored_item, waiting

# ------------------------------------------------------------------------------------------------
# A damaged JSON-lines file: what a crash or a bad card leaves is survived, counted and kept.
# ------------------------------------------------------------------------------------------------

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


# ------------------------------------------------------------------------------------------------
# A `put` nobody waits for any more, on the REAL store, whose worker thread cannot be stopped.
#
# "A store failure on enqueue queues nothing" has to survive a restart as well: the line that
# lands after its caller gave up is taken back, so the announcement is never spoken later.
# ------------------------------------------------------------------------------------------------


class HeldDisk:
    """Stands in for `os.fsync`: the bytes are in the file, and the disk takes its time."""

    def __init__(self) -> None:
        self.answers = threading.Event()
        self.answers.set()
        self.asked = threading.Event()
        self.synced = threading.Semaphore(0)

    def fsync(self, descriptor: int) -> None:
        """Return once the disk answers; ten seconds at most, so a broken test cannot hang."""
        del descriptor
        self.asked.set()
        self.answers.wait(10)
        self.synced.release()


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> HeldDisk:
    held = HeldDisk()
    monkeypatch.setattr(os, "fsync", held.fsync)
    return held


async def _happens(wait: Callable[[], bool]) -> None:
    # Real time, for once: a worker THREAD is awaited, and only ever for something that happens.
    assert await asyncio.to_thread(wait), "the worker thread never got there"


def _failing(code: int) -> Callable[..., int]:
    def fail(*_: object, **__: object) -> int:
        raise OSError(code, os.strerror(code))

    return fail


async def test_a_put_that_outlives_its_time_limit_is_taken_back_and_never_spoken(
    tmp_path: Path, disk: HeldDisk
) -> None:
    path = tmp_path / "outbox.jsonl"
    rig = build_rig(JsonlOutboxStore(path))
    disk.answers.clear()

    attempt = asyncio.ensure_future(rig.outbox.enqueue(draft("the card stalled"), HOOKS))
    await _happens(lambda: disk.asked.wait(10))
    await rig.clock.advance(STORE_TIMEOUT_S)
    with pytest.raises(OutboxStoreError):
        await attempt
    assert await waiting(rig) == [], "the automation was told that nothing was queued"
    assert b"the card stalled" in path.read_bytes(), "and yet the line is in the file"

    disk.answers.set()
    for _late_put_then_the_line_that_takes_it_back in range(2):
        await _happens(lambda: disk.synced.acquire(timeout=10))

    restarted = build_rig(JsonlOutboxStore(path), rig.clock)
    await restarted.outbox.load()
    assert await waiting(restarted) == [], "a restart does not bring it back"
    assert restarted.telemetry.events_named(LogEvent.OUTBOX_EXPIRED) == []


async def test_a_put_whose_caller_hung_up_is_taken_back_and_never_spoken(
    tmp_path: Path, disk: HeldDisk
) -> None:
    path = tmp_path / "outbox.jsonl"
    rig = build_rig(JsonlOutboxStore(path))
    disk.answers.clear()
    attempt = asyncio.ensure_future(rig.outbox.enqueue(draft("the caller hung up"), HOOKS))
    await _happens(lambda: disk.asked.wait(10))

    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    disk.answers.set()
    for _late_put_then_the_line_that_takes_it_back in range(2):
        await _happens(lambda: disk.synced.acquire(timeout=10))

    assert await JsonlOutboxStore(path).load() == ()
    await rig.outbox.enqueue(draft("the next caller is served"), HOOKS)
    assert await waiting(rig) == ["the next caller is served"]


async def test_a_put_given_up_on_while_it_waited_for_its_turn_is_never_written(
    tmp_path: Path, disk: HeldDisk
) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    disk.answers.clear()
    in_the_way = asyncio.ensure_future(store.put(stored_item("in-the-way")))
    await _happens(lambda: disk.asked.wait(10))
    queued = asyncio.ensure_future(store.put(stored_item("queued", "nobody waited for this")))
    await FakeClock().settle()

    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    disk.answers.set()
    await in_the_way

    assert b"nobody waited for this" not in path.read_bytes()
    assert await store.load() == (stored_item("in-the-way"),)


async def test_a_put_that_failed_after_its_line_landed_is_taken_back_before_the_next_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("kept"))

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", _failing(errno.EIO))
        with pytest.raises(OutboxStoreError):
            await store.put(stored_item("doubtful"))

    assert b"doubtful" in path.read_bytes(), "the sync failed; the line had been written"
    assert await store.load() == (stored_item("kept"),)
    assert await JsonlOutboxStore(path).load() == (stored_item("kept"),)


async def test_an_item_that_is_put_again_after_a_failed_attempt_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The queue mints a new id for every attempt, but the port does not promise that.
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", _failing(errno.EIO))
        with pytest.raises(OutboxStoreError):
            await store.put(stored_item("second-time-lucky"))

    await store.put(stored_item("second-time-lucky"))

    assert await store.load() == (stored_item("second-time-lucky"),)
    assert await JsonlOutboxStore(path).load() == (stored_item("second-time-lucky"),)


async def test_taking_a_put_back_is_tried_again_when_the_disk_refuses_that_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("kept"))
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", _failing(errno.EIO))
        with pytest.raises(OutboxStoreError):
            await store.put(stored_item("doubtful"))
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", _failing(errno.ENOSPC))
        with pytest.raises(OutboxStoreError):
            await store.discard(OutboxItemId("something-else"))

    await store.discard(OutboxItemId("something-else"))

    assert await JsonlOutboxStore(path).load() == (stored_item("kept"),)

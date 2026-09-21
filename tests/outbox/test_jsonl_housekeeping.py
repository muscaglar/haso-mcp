"""The JSON-lines file over time: dead lines, rewrites, a bounded size, and the disk reached."""

from __future__ import annotations

import asyncio
import errno
import os
import threading
from pathlib import Path

import pytest

from haso_house import outbox as outbox_module
from haso_house.domain.ids import OutboxItemId
from haso_house.outbox import JsonlOutboxStore
from haso_house.ports.stores import OutboxStoreError
from tests.outbox.builders import records_in, stored_item


async def test_load_rewrites_the_file_without_its_dead_lines(tmp_path: Path) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    for number in range(10):
        await store.put(stored_item(f"item-{number}"))
    for number in range(9):
        await store.discard(OutboxItemId(f"item-{number}"))
    assert len(records_in(path)) == 19

    assert await store.load() == (stored_item("item-9"),)

    assert len(records_in(path)) == 1
    assert not path.with_name("outbox.jsonl.tmp").exists()
    assert await JsonlOutboxStore(path).load() == (stored_item("item-9"),)


async def test_a_file_that_cannot_be_tidied_is_still_read(tmp_path: Path) -> None:
    # A full card, a read-only remount, a directory the service user cannot create files in.
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    await store.put(stored_item("item-2"))
    await store.discard(OutboxItemId("item-1"))
    untouched = path.read_bytes()
    path.with_name("outbox.jsonl.tmp").mkdir()

    assert await store.load() == (stored_item("item-2"),), "tidying is housekeeping, not reading"

    assert store.compaction_failed is True, "and the operator can find out"
    assert path.read_bytes() == untouched
    path.with_name("outbox.jsonl.tmp").rmdir()
    assert await store.load() == (stored_item("item-2"),)
    assert store.compaction_failed is False
    assert len(records_in(path)) == 1


async def test_the_file_stays_bounded_whatever_a_looping_automation_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox_module, "COMPACT_AFTER_APPENDS", 16)
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("long-lived"))
    longest = 0

    for number in range(200):
        await store.put(stored_item(f"item-{number}"))
        await store.discard(OutboxItemId(f"item-{number}"))
        longest = max(longest, len(records_in(path)))

    assert longest <= 16 + 2, "live items plus the appends since the last rewrite"
    assert await store.load() == (stored_item("long-lived"),)


async def test_the_file_stays_bounded_when_the_disk_takes_every_line_and_fails_every_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The worst card: each failed put leaves a line behind, and so does each try to take it back.
    monkeypatch.setattr(outbox_module, "COMPACT_AFTER_APPENDS", 16)
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("long-lived"))

    def failing_fsync(descriptor: int) -> None:
        raise OSError(errno.EIO, os.strerror(errno.EIO), descriptor)

    monkeypatch.setattr(os, "fsync", failing_fsync)
    for number in range(200):
        with pytest.raises(OutboxStoreError):
            await store.put(stored_item(f"item-{number}"))

    assert len(records_in(path)) <= 16 + 2, "lines that MAY have landed count towards the rewrite"


async def test_a_rewrite_that_fails_fails_the_put_before_anything_was_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unlike at load, this failure is not forgiven: a file that cannot shrink must not grow.
    monkeypatch.setattr(outbox_module, "COMPACT_AFTER_APPENDS", 1)
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    path.with_name("outbox.jsonl.tmp").mkdir()

    with pytest.raises(OutboxStoreError):
        await store.put(stored_item("item-2"))

    assert len(records_in(path)) == 1
    path.with_name("outbox.jsonl.tmp").rmdir()
    await store.put(stored_item("item-2"))
    assert await store.load() == (stored_item("item-1"), stored_item("item-2"))


async def test_a_write_that_arrives_during_a_rewrite_waits_for_it_and_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonlOutboxStore(tmp_path / "outbox.jsonl")
    await store.put(stored_item("item-1"))
    await store.discard(OutboxItemId("item-1"))
    rewriting, release = threading.Event(), threading.Event()
    real_replace = Path.replace

    def held_replace(self: Path, target: Path) -> Path:
        rewriting.set()
        release.wait(10)
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", held_replace)
    loading = asyncio.ensure_future(store.load())
    await asyncio.to_thread(rewriting.wait, 10)
    late = asyncio.ensure_future(store.put(stored_item("arrived-during-the-rewrite")))
    try:
        # Real time, for once: file work runs in operating-system threads, and "it did not
        # write yet" has no signal to wait for. The only way this wait can mislead is a FALSE
        # GREEN: a store without its single worker whose append takes longer than the wait.
        finished, _ = await asyncio.wait({late}, timeout=0.2)
        assert not finished, "appended to the old file, it would vanish with it"
    finally:
        release.set()
    await asyncio.gather(loading, late)

    assert await store.load() == (stored_item("arrived-during-the-rewrite"),)


async def test_every_record_has_reached_the_disk_before_its_call_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "outbox.jsonl"
    sizes_when_synced: list[int] = []
    real_fsync = os.fsync

    def recording_fsync(descriptor: int) -> None:
        sizes_when_synced.append(os.fstat(descriptor).st_size)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    store = JsonlOutboxStore(path)

    await store.put(stored_item("item-1"))
    after_the_put = path.stat().st_size
    assert sizes_when_synced == [after_the_put], "one sync a record, of the WHOLE record"

    await store.discard(OutboxItemId("item-1"))
    assert sizes_when_synced == [after_the_put, path.stat().st_size]


async def test_a_rewrite_has_reached_the_disk_before_it_replaces_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("item-1"))
    await store.put(stored_item("item-2"))
    await store.discard(OutboxItemId("item-1"))
    steps: list[tuple[str, int, int]] = []
    real_fsync, real_replace = os.fsync, Path.replace

    def recording_fsync(descriptor: int) -> None:
        status = os.fstat(descriptor)
        steps.append(("synced", status.st_ino, status.st_size))
        real_fsync(descriptor)

    def recording_replace(self: Path, target: Path) -> Path:
        status = self.stat()
        steps.append(("replaced the file", status.st_ino, status.st_size))
        return real_replace(self, target)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    monkeypatch.setattr(Path, "replace", recording_replace)

    await store.load()

    rewritten = path.stat()
    assert steps == [
        ("synced", rewritten.st_ino, rewritten.st_size),
        ("replaced the file", rewritten.st_ino, rewritten.st_size),
    ], "a crash right after the rename must not leave an empty or half-written outbox"

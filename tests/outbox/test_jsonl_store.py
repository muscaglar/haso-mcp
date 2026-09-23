"""The JSON-lines file: it keeps every word, is private, bounded, and whole through a rewrite."""

from __future__ import annotations

import asyncio
import errno
import os
import stat
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house import outbox as outbox_module
from haso_house.domain import OutboxItemId, OutboxPriority
from haso_house.outbox import JsonlOutboxStore
from haso_house.ports import OutboxStore, OutboxStoreError
from tests.outbox.rig import LOUNGE, records_in, stored_item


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


# ------------------------------------------------------------------------------------------------
# The JSON-lines file over time: rewrites, a bounded size, and the disk reached.
# ------------------------------------------------------------------------------------------------


async def test_the_file_stays_bounded_whatever_a_looping_automation_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox_module, "COMPACT_AFTER_APPENDS", 16)
    path = tmp_path / "outbox.jsonl"
    store = JsonlOutboxStore(path)
    await store.put(stored_item("long-lived"))
    longest = 0
    rewrites: list[Path] = []
    real_replace = Path.replace

    def counting_replace(self: Path, target: Path) -> Path:
        rewrites.append(target)
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", counting_replace)
    for number in range(200):
        await store.put(stored_item(f"item-{number}"))
        await store.discard(OutboxItemId(f"item-{number}"))
        longest = max(longest, len(records_in(path)))

    assert longest <= 16 + 2, "live items plus the appends since the last rewrite"
    # A whole-file rewrite is two syncs and a rename on an SD card: one for every SIXTEEN
    # appends, never one for every announcement once the first rewrite has happened.
    assert 400 // 16 - 1 <= len(rewrites) <= 400 // 16 + 1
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

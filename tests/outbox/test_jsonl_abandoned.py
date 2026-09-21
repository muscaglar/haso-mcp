"""A `put` nobody waits for any more, on the REAL store, whose worker thread cannot be stopped.

"A store failure on enqueue queues nothing" has to survive a restart as well: the line that
lands after its caller gave up is taken back, so the announcement is never spoken later.
"""

from __future__ import annotations

import asyncio
import errno
import os
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from haso_house.domain.ids import OutboxItemId
from haso_house.outbox import STORE_TIMEOUT_S, JsonlOutboxStore
from haso_house.ports.stores import OutboxStoreError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.fake_clock import FakeClock
from tests.outbox.builders import HOOKS, build_rig, draft, stored_item, waiting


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

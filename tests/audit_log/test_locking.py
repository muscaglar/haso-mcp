"""Who may touch the audit files when: a lock per FILE, held for as short a time as will do.

Appending, rotating and opening the files for a read exclude each other, also between two logs on
one path and between processes, because the lock is on a file beside the log. Reading the opened
files needs no lock, so an operator's `tail` cannot hold up the DECISION record of an action.
The tests ask for the lock themselves, without waiting, from inside the thread that does the work.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.held import (
    SOON_S,
    Checkpoint,
    Hold,
    at_decode,
    at_fsync,
    at_lock,
    at_open_for_reading,
    at_rename,
)
from tests.audit_log.records import numbered, numbers


def _two_per_file(log_path: Path, line_size: int) -> JsonlAuditLog:
    return JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=line_size * 5 // 2)


async def test_the_files_are_locked_while_a_line_is_written_and_free_again_afterwards(
    log: JsonlAuditLog, log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked_at_sync: list[bool] = []
    at_fsync(monkeypatch, lambda: locked_at_sync.append(disk.is_locked(log_path)))

    await log.record(numbered(1))

    assert locked_at_sync == [True]
    assert not disk.is_locked(log_path)


async def test_the_files_are_locked_while_they_are_rotated(
    log_path: Path, line_size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _two_per_file(log_path, line_size)
    locked_at_rename: list[bool] = []
    at_rename(monkeypatch, lambda: locked_at_rename.append(disk.is_locked(log_path)))

    for number in range(1, 6):
        await log.record(numbered(number))

    assert locked_at_rename == [True, True, True], "one rename, then two: every one under the lock"


async def test_a_read_opens_every_file_under_the_lock_and_reads_them_without_it(
    log_path: Path, line_size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _two_per_file(log_path, line_size)
    for number in range(1, 6):
        await log.record(numbered(number))
    locked_at_open: list[bool] = []
    locked_at_decode: list[bool] = []
    at_open_for_reading(monkeypatch, lambda: locked_at_open.append(disk.is_locked(log_path)))
    at_decode(monkeypatch, lambda: locked_at_decode.append(disk.is_locked(log_path)))

    assert numbers(await log.tail(50)) == [1, 2, 3, 4, 5]

    assert locked_at_open == [True, True, True], "a rotation cannot slip in between two files"
    assert locked_at_decode, "lines were decoded"
    assert not any(locked_at_decode), "and nobody was kept waiting while they were"


async def test_a_long_read_does_not_hold_up_a_write(
    log: JsonlAuditLog, log_path: Path, hold: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in (1, 2):
        await log.record(numbered(number))
    at_decode(monkeypatch, hold.here)
    reading = asyncio.ensure_future(log.tail(50))
    assert await hold.reached()

    await asyncio.wait_for(log.record(numbered(3)), SOON_S)

    assert disk.numbers_in(log_path) == [1, 2, 3], "the write went through while the read ran"
    assert not reading.done()
    hold.let_go()
    assert numbers(await reading)[:2] == [1, 2], "everything that was there when it began"


async def test_a_read_that_arrives_in_the_middle_of_a_rotation_waits_and_sees_every_record_once(
    log_path: Path,
    line_size: int,
    hold: Hold,
    checkpoint: Checkpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _two_per_file(log_path, line_size)
    for number in range(1, 5):
        await log.record(numbered(number))
    at_rename(monkeypatch, hold.here)
    rotating = asyncio.ensure_future(log.record(numbered(5)))
    assert await hold.reached()

    at_lock(monkeypatch, checkpoint.here)
    reading = asyncio.ensure_future(log.tail(50))
    assert await checkpoint.reached(), "the read asked for the lock the rotation holds"
    hold.let_go()

    assert numbers(await reading) == [1, 2, 3, 4, 5], "it waited until the rotation was over"
    await rotating


async def test_two_logs_on_one_path_take_turns_and_lose_nothing(
    log_path: Path, line_size: int
) -> None:
    telemetry = RecordingTelemetry()
    logs = [
        JsonlAuditLog(log_path, telemetry, max_bytes=3 * line_size, keep_files=500)
        for _ in range(2)
    ]

    await asyncio.gather(*(logs[number % 2].record(numbered(number)) for number in range(1, 201)))

    assert sorted(numbers(await logs[0].tail(500))) == list(range(1, 201))
    in_files = [disk.numbers_in(log_path.with_name(name)) for name in disk.audit_files(log_path)]
    assert all(1 <= len(found) <= 3 for found in in_files), "whole lines, inside the budget"
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX notion")
async def test_the_lock_file_holds_nothing_and_is_its_owners_alone(
    log: JsonlAuditLog, log_path: Path
) -> None:
    await log.record(numbered(1))
    await log.tail(1)

    assert disk.size(disk.lock_file(log_path)) == 0
    assert oct(disk.mode(disk.lock_file(log_path))) == "0o600"

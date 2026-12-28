"""Rotation keeps the log inside its budget and loses no record; a lock per file keeps it whole."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog, read_audit_since
from haso_house.ports import AuditReadError, AuditWriteError, LogEvent, MetricName
from haso_house.testing import FakeClock, RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.disk import as_line, numbered, numbers
from tests.audit_log.rig import (
    SOON_S,
    Checkpoint,
    Hold,
    at_decode,
    at_fsync,
    at_lock,
    at_open_for_reading,
    at_rename,
)

# ------------------------------------------------------------------------------------------------
# Rotation: the log stays inside its budget, and no record is lost or split on the way.
# ------------------------------------------------------------------------------------------------


def _two_per_file(log_path: Path, line_size: int, keep_files: int = 5) -> JsonlAuditLog:
    # Two and a half lines: the third record "would pass" the budget, so it starts a new file.
    return JsonlAuditLog(
        log_path,
        RecordingTelemetry(),
        max_bytes=line_size * 5 // 2,
        keep_files=keep_files,
        clock=FakeClock(),
    )


async def test_a_file_exactly_at_its_budget_is_not_rotated(log_path: Path, line_size: int) -> None:
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=3 * line_size, clock=FakeClock())

    for number in (1, 2, 3):
        await log.record(numbered(number))

    assert disk.audit_files(log_path) == ["audit.jsonl"]
    assert disk.size(log_path) == 3 * line_size


async def test_a_write_that_would_pass_the_budget_goes_to_a_new_file(
    log_path: Path, line_size: int
) -> None:
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=3 * line_size, clock=FakeClock())
    for number in (1, 2, 3):
        await log.record(numbered(number))
    full = disk.read(log_path)

    await log.record(numbered(4))

    assert disk.audit_files(log_path) == ["audit.1.jsonl", "audit.jsonl"]
    assert disk.read(log_path.with_name("audit.1.jsonl")) == full, "renamed, never rewritten"
    assert disk.numbers_in(log_path) == [4]


async def test_no_record_is_lost_split_or_out_of_order_across_many_rotations(
    log_path: Path, line_size: int
) -> None:
    # More than nine old files on purpose: `audit_keep_files` goes up to 100, and as TEXT
    # "audit.10" sorts before "audit.2", which would hand an operator the trail out of order and
    # end the week `insights` reads at the first file that seems to hold only older records.
    log = _two_per_file(log_path, line_size, keep_files=30)

    for number in range(1, 50):
        await log.record(numbered(number))

    oldest_first = [f"audit.{number}.jsonl" for number in range(24, 0, -1)] + ["audit.jsonl"]
    assert disk.audit_files(log_path) == sorted(oldest_first)
    in_files = [disk.numbers_in(log_path.with_name(name)) for name in oldest_first]
    assert in_files == [[n, n + 1] for n in range(1, 48, 2)] + [[49]], "each line a whole record"
    assert numbers(await log.tail(100)) == list(range(1, 50))
    assert numbers(await log.tail(30)) == list(range(20, 50))
    assert numbers(read_audit_since(log_path, numbered(5).at).records) == list(range(5, 50))


async def test_at_most_keep_files_old_files_remain(log_path: Path, line_size: int) -> None:
    log = _two_per_file(log_path, line_size, keep_files=2)

    for number in range(1, 40):
        await log.record(numbered(number))

    assert disk.audit_files(log_path) == ["audit.1.jsonl", "audit.2.jsonl", "audit.jsonl"]
    assert numbers(await log.tail(50)) == [35, 36, 37, 38, 39], "the oldest records went first"
    budget = line_size * 5 // 2
    assert disk.bytes_on_disk(log_path) <= (2 + 1) * budget, "this log cannot fill the disk"


async def test_history_that_rotation_deletes_is_reported_with_how_far_back_it_reached(
    log_path: Path, line_size: int
) -> None:
    clock, telemetry = FakeClock(), RecordingTelemetry()
    log = JsonlAuditLog(
        log_path, telemetry, max_bytes=line_size * 5 // 2, keep_files=1, clock=clock
    )
    for number in range(1, 5):  # two full files: nothing has been deleted yet
        await log.record(numbered(number))
    assert telemetry.events_named(LogEvent.AUDIT_HISTORY_DROPPED) == []
    three_days_ago = clock.now().timestamp() - 3 * 86400
    os.utime(log_path.with_name("audit.1.jsonl"), (three_days_ago, three_days_ago))

    await log.record(numbered(5))  # rotates again, and records 1 and 2 are gone

    (dropped,) = telemetry.events_named(LogEvent.AUDIT_HISTORY_DROPPED)
    assert dropped.fields == {"age_s": 3 * 86400}  # days, not months: the trail is being wrapped
    assert numbers(await log.tail(50)) == [3, 4, 5]


async def test_keeping_no_old_files_discards_the_full_file(log_path: Path, line_size: int) -> None:
    log = _two_per_file(log_path, line_size, keep_files=0)

    for number in range(1, 6):
        await log.record(numbered(number))

    assert disk.audit_files(log_path) == ["audit.jsonl"]
    assert numbers(await log.tail(50)) == [5]


async def test_tail_continues_into_the_rotated_files_most_recent_first(
    log_path: Path, line_size: int
) -> None:
    log = _two_per_file(log_path, line_size, keep_files=10)
    for number in range(1, 8):
        await log.record(numbered(number))
    assert disk.numbers_in(log_path) == [7], "the current file alone cannot answer"

    assert numbers(await log.tail(3)) == [5, 6, 7]
    assert numbers(await log.tail(6)) == [2, 3, 4, 5, 6, 7]


async def test_the_rotated_files_are_read_when_there_is_no_current_file(
    log: JsonlAuditLog, log_path: Path
) -> None:
    # Where a crash, or a disk that filled up, struck between a rotation and the next line.
    disk.write(log_path.with_name("audit.2.jsonl"), as_line(numbered(1)))
    disk.write(log_path.with_name("audit.1.jsonl"), as_line(numbered(2)), as_line(numbered(3)))

    assert numbers(await log.tail(10)) == [1, 2, 3]


async def test_an_offline_read_returns_the_records_from_a_time_on_out_of_every_file(
    log_path: Path, line_size: int
) -> None:
    log = _two_per_file(log_path, line_size, keep_files=10)
    # Records are not in time order: number 0 was stamped before the clock was set after a boot.
    unset_clock = replace(numbered(0), at=numbered(0).at - timedelta(days=365))
    for record in (*map(numbered, range(1, 5)), unset_clock, *map(numbered, range(5, 8))):
        await log.record(record)

    assert numbers(read_audit_since(log_path, numbered(3).at).records) == [3, 4, 5, 6, 7]
    assert numbers(read_audit_since(log_path, numbered(1).at).records) == [1, 2, 3, 4, 5, 6, 7]
    assert read_audit_since(log_path, numbered(8).at).records == ()
    assert read_audit_since(log_path.parent / "no" / "audit.jsonl", numbered(1).at).records == ()


def test_an_offline_read_goes_past_a_file_that_holds_no_record(log_path: Path) -> None:
    # An empty current file is what a crash between a rotation and the next line leaves behind.
    disk.write(log_path.with_name("audit.1.jsonl"), as_line(numbered(1)), as_line(numbered(2)))
    disk.make_empty_file(log_path)

    assert numbers(read_audit_since(log_path, numbered(2).at).records) == [2]


def test_an_offline_read_of_a_log_that_cannot_be_read_is_a_read_error(log_path: Path) -> None:
    disk.make_directory(log_path)

    with pytest.raises(AuditReadError, match=r"audit\.jsonl could not be read: \w+Error"):
        read_audit_since(log_path, numbered(1).at)


async def test_a_record_larger_than_the_budget_gets_a_file_of_its_own(log_path: Path) -> None:
    log = JsonlAuditLog(
        log_path, RecordingTelemetry(), max_bytes=10, keep_files=5, clock=FakeClock()
    )

    for number in (1, 2, 3):
        await log.record(numbered(number))

    in_files = {
        name: disk.numbers_in(log_path.with_name(name)) for name in disk.audit_files(log_path)
    }
    assert in_files == {"audit.2.jsonl": [1], "audit.1.jsonl": [2], "audit.jsonl": [3]}
    assert numbers(await log.tail(50)) == [1, 2, 3]


async def test_an_empty_file_is_written_to_rather_than_rotated(log_path: Path) -> None:
    disk.make_empty_file(log_path)
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=10, clock=FakeClock())

    await log.record(numbered(1))

    assert disk.audit_files(log_path) == ["audit.jsonl"]


async def test_old_files_beyond_a_lowered_keep_files_go_at_the_next_rotation(
    log_path: Path, line_size: int
) -> None:
    for number in (1, 3, 7):
        disk.write(log_path.with_name(f"audit.{number}.jsonl"), as_line(numbered(100 - number)))
    log = _two_per_file(log_path, line_size, keep_files=3)

    for number in (101, 102, 103):
        await log.record(numbered(number))

    assert disk.audit_files(log_path) == ["audit.1.jsonl", "audit.2.jsonl", "audit.jsonl"]
    assert numbers(await log.tail(50)) == [99, 101, 102, 103]


def test_an_offline_read_counts_the_lines_that_are_no_record(log_path: Path) -> None:
    torn = as_line(numbered(9))[:40] + b"\n"
    newer_kind = as_line(numbered(9)).replace(b'"decision"', b'"gossip"')
    disk.write(log_path.with_name("audit.1.jsonl"), as_line(numbered(1)), torn, b"\n")
    disk.write(log_path, as_line(numbered(2)), newer_kind, as_line(numbered(3)))

    read = read_audit_since(log_path, numbered(1).at)

    assert (numbers(read.records), read.unreadable) == ([1, 2, 3], 2), "a blank line is no loss"


async def test_files_that_only_look_like_rotated_ones_are_left_alone(
    log_path: Path, line_size: int
) -> None:
    bystanders = [
        "audit.old.jsonl",
        "audit.01.jsonl",
        "audit.1.jsonl.bak",
        "outbox.1.jsonl",
        "audit.20260302.jsonl",
    ]
    for name in bystanders:
        disk.write(log_path.with_name(name), as_line(numbered(999)))
    log = _two_per_file(log_path, line_size, keep_files=1)

    for number in range(1, 8):
        await log.record(numbered(number))

    assert all(disk.exists(log_path.with_name(name)) for name in bystanders)
    assert 999 not in numbers(await log.tail(50))


async def test_writers_at_the_same_time_lose_nothing_across_rotations(
    log_path: Path, line_size: int
) -> None:
    telemetry = RecordingTelemetry()
    log = JsonlAuditLog(
        log_path, telemetry, max_bytes=3 * line_size, keep_files=50, clock=FakeClock()
    )

    await asyncio.gather(*(log.record(numbered(number)) for number in range(1, 41)))

    assert sorted(numbers(await log.tail(100))) == list(range(1, 41))
    in_files = [disk.numbers_in(log_path.with_name(name)) for name in disk.audit_files(log_path)]
    assert all(1 <= len(found) <= 3 for found in in_files), "whole lines, inside the budget"
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0


async def test_a_rotation_that_fails_is_a_write_error_and_loses_nothing(
    log_path: Path, line_size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _two_per_file(log_path, line_size, keep_files=5)
    for number in (1, 2):
        await log.record(numbered(number))

    def refuse(self: Path, target: Path) -> Path:
        raise PermissionError(13, "Permission denied", str(target))

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", refuse)
        with pytest.raises(AuditWriteError):
            await log.record(numbered(3))

    assert disk.numbers_in(log_path) == [1, 2], "the full file is untouched"
    await log.record(numbered(4))
    assert numbers(await log.tail(50)) == [1, 2, 4]


@pytest.mark.parametrize(("max_bytes", "keep_files"), [(0, 5), (1024, -1)])
def test_a_budget_that_makes_no_sense_is_refused(
    log_path: Path, max_bytes: int, keep_files: int
) -> None:
    with pytest.raises(ValueError, match=r"max_bytes|keep_files"):
        JsonlAuditLog(
            log_path,
            RecordingTelemetry(),
            max_bytes=max_bytes,
            keep_files=keep_files,
            clock=FakeClock(),
        )


# ------------------------------------------------------------------------------------------------
# Who may touch the audit files when: a lock per FILE, held for as short a time as will do.
#
# Appending, rotating and opening the files for a read exclude each other, also between two logs on
# one path and between processes, because the lock is on a file beside the log. Reading the opened
# files needs no lock, so an operator's `tail` cannot hold up the DECISION record of an action.
# The tests ask for the lock themselves, without waiting, from inside the thread that does the work.
# ------------------------------------------------------------------------------------------------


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


async def test_a_read_leaves_no_file_behind(log_path: Path) -> None:
    # `insights` as root, after a backup was put back without its lock: root's own lock file
    # would keep the server from writing, and every action would be refused.
    disk.write(log_path, as_line(numbered(1)))
    log = JsonlAuditLog(log_path, RecordingTelemetry(), clock=FakeClock())

    assert numbers(read_audit_since(log_path, numbered(1).at).records) == [1]
    assert numbers(await log.tail(5)) == [1]

    assert [path.name for path in log_path.parent.iterdir()] == [log_path.name]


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
        JsonlAuditLog(
            log_path, telemetry, max_bytes=3 * line_size, keep_files=500, clock=FakeClock()
        )
        for _ in range(2)
    ]

    await asyncio.gather(*(logs[number % 2].record(numbered(number)) for number in range(1, 61)))

    assert sorted(numbers(await logs[0].tail(500))) == list(range(1, 61))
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

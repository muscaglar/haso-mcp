"""Rotation: the log stays inside its budget, and no record is lost or split on the way."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.records import as_line, numbered, numbers


def _two_per_file(log_path: Path, line_size: int, keep_files: int) -> JsonlAuditLog:
    # Two and a half lines: the third record "would pass" the budget, so it starts a new file.
    return JsonlAuditLog(
        log_path, RecordingTelemetry(), max_bytes=line_size * 5 // 2, keep_files=keep_files
    )


async def test_a_file_exactly_at_its_budget_is_not_rotated(log_path: Path, line_size: int) -> None:
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=3 * line_size)

    for number in (1, 2, 3):
        await log.record(numbered(number))

    assert disk.audit_files(log_path) == ["audit.jsonl"]
    assert disk.size(log_path) == 3 * line_size


async def test_a_write_that_would_pass_the_budget_goes_to_a_new_file(
    log_path: Path, line_size: int
) -> None:
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=3 * line_size)
    for number in (1, 2, 3):
        await log.record(numbered(number))
    full = disk.read(log_path)

    await log.record(numbered(4))

    assert disk.audit_files(log_path) == ["audit.1.jsonl", "audit.jsonl"]
    assert disk.read(log_path.with_name("audit.1.jsonl")) == full, "renamed, never rewritten"
    assert disk.numbers_in(log_path) == [4]


async def test_no_record_is_lost_or_split_across_rotations(log_path: Path, line_size: int) -> None:
    log = _two_per_file(log_path, line_size, keep_files=10)

    for number in range(1, 10):
        await log.record(numbered(number))

    oldest_first = [f"audit.{number}.jsonl" for number in (4, 3, 2, 1)] + ["audit.jsonl"]
    assert disk.audit_files(log_path) == sorted(oldest_first)
    in_files = [disk.numbers_in(log_path.with_name(name)) for name in oldest_first]
    assert in_files == [[1, 2], [3, 4], [5, 6], [7, 8], [9]], "every line is a whole record"
    assert numbers(await log.tail(50)) == list(range(1, 10))


async def test_at_most_keep_files_old_files_remain(log_path: Path, line_size: int) -> None:
    log = _two_per_file(log_path, line_size, keep_files=2)

    for number in range(1, 40):
        await log.record(numbered(number))

    assert disk.audit_files(log_path) == ["audit.1.jsonl", "audit.2.jsonl", "audit.jsonl"]
    assert numbers(await log.tail(50)) == [35, 36, 37, 38, 39], "the oldest records went first"
    budget = line_size * 5 // 2
    assert disk.bytes_on_disk(log_path) <= (2 + 1) * budget, "this log cannot fill the disk"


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


async def test_a_record_larger_than_the_budget_gets_a_file_of_its_own(log_path: Path) -> None:
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=10, keep_files=5)

    for number in (1, 2, 3):
        await log.record(numbered(number))

    in_files = {
        name: disk.numbers_in(log_path.with_name(name)) for name in disk.audit_files(log_path)
    }
    assert in_files == {"audit.2.jsonl": [1], "audit.1.jsonl": [2], "audit.jsonl": [3]}
    assert numbers(await log.tail(50)) == [1, 2, 3]


async def test_an_empty_file_is_written_to_rather_than_rotated(log_path: Path) -> None:
    disk.make_empty_file(log_path)
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=10)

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


async def test_files_that_only_look_like_rotated_ones_are_left_alone(
    log_path: Path, line_size: int
) -> None:
    bystanders = ["audit.old.jsonl", "audit.01.jsonl", "audit.1.jsonl.bak", "outbox.1.jsonl"]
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
    log = JsonlAuditLog(log_path, telemetry, max_bytes=3 * line_size, keep_files=50)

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


@pytest.mark.parametrize(("max_bytes", "keep_files"), [(0, 5), (-1, 5), (1024, -1)])
def test_a_budget_that_makes_no_sense_is_refused(
    log_path: Path, max_bytes: int, keep_files: int
) -> None:
    with pytest.raises(ValueError, match=r"max_bytes|keep_files"):
        JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=max_bytes, keep_files=keep_files)

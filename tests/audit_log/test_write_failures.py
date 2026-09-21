"""What happens when the disk says no: the error callers fail closed on, and its telemetry."""

from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path

import pytest

from haso_house.audit import AuditReadError, JsonlAuditLog
from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.ids import ClientId
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.held import Hold, at_fsync
from tests.audit_log.records import numbered, numbers


def _durations(telemetry: RecordingTelemetry) -> list[float]:
    return [m.value for m in telemetry.metrics if m.metric is MetricName.AUDIT_WRITE_DURATION]


async def test_a_written_record_is_counted_by_kind_and_timed(
    log: JsonlAuditLog, telemetry: RecordingTelemetry
) -> None:
    await log.record(numbered(1, AuditKind.DECISION))
    await log.record(numbered(2, AuditKind.DECISION))
    await log.record(numbered(3, AuditKind.AUTH))

    assert telemetry.total(MetricName.AUDIT_RECORDS, kind=AuditKind.DECISION) == 2
    assert telemetry.total(MetricName.AUDIT_RECORDS, kind=AuditKind.AUTH) == 1
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0
    assert _durations(telemetry) == [0.0, 0.0, 0.0], "one each, and no fake time went by"
    assert telemetry.events == [], "a write that worked is not worth a log line"


async def test_how_long_a_write_took_is_read_from_the_clock_the_log_was_given(
    log: JsonlAuditLog,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    hold: Hold,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at_fsync(monkeypatch, hold.here)
    writing = asyncio.ensure_future(log.record(numbered(1)))
    assert await hold.reached()

    await clock.advance(0.25)
    hold.let_go()
    await writing

    assert _durations(telemetry) == [0.25]


async def test_how_long_a_failure_took_is_read_from_that_clock_too(
    log: JsonlAuditLog,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    hold: Hold,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at_fsync(monkeypatch, hold.here, then_fail=OSError(errno.ENOSPC, "No space left on device"))
    writing = asyncio.ensure_future(log.record(numbered(1)))
    assert await hold.reached()

    await clock.advance(0.5)
    hold.let_go()
    with pytest.raises(AuditWriteError):
        await writing

    assert _durations(telemetry) == [0.5]


async def test_a_log_that_was_given_no_clock_times_its_writes_on_the_hosts(
    log_path: Path, telemetry: RecordingTelemetry
) -> None:
    await JsonlAuditLog(log_path, telemetry).record(numbered(1))

    [seconds] = _durations(telemetry)
    assert 0 <= seconds < 60


async def test_a_directory_that_does_not_exist_is_a_write_error(
    tmp_path: Path, telemetry: RecordingTelemetry
) -> None:
    log = JsonlAuditLog(tmp_path / "missing" / "audit.jsonl", telemetry)

    with pytest.raises(AuditWriteError) as raised:
        await log.record(numbered(1, AuditKind.DECISION))

    assert isinstance(raised.value.__cause__, FileNotFoundError)
    [event] = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert event.level is LogLevel.ERROR
    assert event.fields == {"kind": AuditKind.DECISION, "error_type": "FileNotFoundError"}
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert telemetry.total(MetricName.AUDIT_RECORDS) == 0, "a record that failed is not counted"
    assert len(_durations(telemetry)) == 1, "how long a failure took is worth knowing too"


async def test_a_path_that_is_not_a_file_is_a_write_error(
    log_path: Path, telemetry: RecordingTelemetry
) -> None:
    disk.make_directory(log_path)
    log = JsonlAuditLog(log_path, telemetry, max_bytes=1)

    with pytest.raises(AuditWriteError):
        await log.record(numbered(1))

    assert disk.is_directory(log_path), "whatever is in the way is never rotated aside"
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1


async def test_a_full_disk_is_a_write_error(
    log: JsonlAuditLog, telemetry: RecordingTelemetry, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_space(descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", no_space)

    with pytest.raises(AuditWriteError):
        await log.record(numbered(1, AuditKind.EXECUTION))

    [event] = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert event.fields == {"kind": AuditKind.EXECUTION, "error_type": "OSError"}
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1


async def test_a_record_counts_as_written_only_once_the_disk_has_it(
    log: JsonlAuditLog, log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_the_file_when_synced: list[bytes] = []
    real_fsync = os.fsync

    def remember(descriptor: int) -> None:
        real_fsync(descriptor)
        in_the_file_when_synced.append(disk.read(log_path))

    monkeypatch.setattr(os, "fsync", remember)

    await log.record(numbered(1))
    await log.record(numbered(2))

    assert len(in_the_file_when_synced) == 2, "one sync to the disk per record"
    assert in_the_file_when_synced[1] == disk.read(log_path), "the line was there before the sync"


async def test_the_error_names_the_file_and_the_cause_and_nothing_of_the_record(
    tmp_path: Path, telemetry: RecordingTelemetry
) -> None:
    log = JsonlAuditLog(tmp_path / "missing" / "audit.jsonl", telemetry)
    record = AuditRecord(
        at=ELM_EPOCH,
        kind=AuditKind.TOOL_CALL,
        client_id=ClientId("kitchen-node"),
        text="open the garage door",
    )

    with pytest.raises(AuditWriteError) as raised:
        await log.record(record)

    message = str(raised.value)
    assert "audit.jsonl" in message
    assert "FileNotFoundError" in message
    assert "garage" not in message
    assert "kitchen-node" not in message
    assert str(tmp_path) not in message


async def test_the_log_recovers_as_soon_as_the_disk_does(
    tmp_path: Path, telemetry: RecordingTelemetry
) -> None:
    log = JsonlAuditLog(tmp_path / "data" / "audit.jsonl", telemetry)
    with pytest.raises(AuditWriteError):
        await log.record(numbered(1))

    disk.make_directory(tmp_path / "data")
    await log.record(numbered(2))

    assert numbers(await log.tail(10)) == [2]
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert telemetry.total(MetricName.AUDIT_RECORDS) == 1


async def test_a_log_that_cannot_be_read_is_a_read_error_not_an_empty_log(
    log_path: Path, telemetry: RecordingTelemetry
) -> None:
    disk.make_directory(log_path)
    log = JsonlAuditLog(log_path, telemetry)

    with pytest.raises(AuditReadError) as raised:
        await log.tail(10)

    assert isinstance(raised.value.__cause__, OSError)
    assert "audit.jsonl" in str(raised.value)

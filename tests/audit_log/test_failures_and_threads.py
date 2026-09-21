"""When the disk says no or hangs: the error callers fail closed on, and the threads it may cost."""

from __future__ import annotations

import asyncio
import errno
import gc
import os
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any, cast

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.domain import AuditKind, AuditRecord, ClientId
from haso_house.ports import AuditReadError, AuditWriteError, LogEvent, LogLevel, MetricName
from haso_house.testing import ELM_EPOCH, FakeClock, RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.disk import numbered, numbers
from tests.audit_log.rig import PATIENCE_S, SOON_S, Hold, at_fsync, at_open_for_reading

# ------------------------------------------------------------------------------------------------
# What happens when the disk says no: the error callers fail closed on, and its telemetry.
# ------------------------------------------------------------------------------------------------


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
    await JsonlAuditLog(log_path, telemetry, clock=FakeClock()).record(numbered(1))

    [seconds] = _durations(telemetry)
    assert 0 <= seconds < 60


async def test_a_directory_that_does_not_exist_is_a_write_error(
    tmp_path: Path, telemetry: RecordingTelemetry
) -> None:
    log = JsonlAuditLog(tmp_path / "missing" / "audit.jsonl", telemetry, clock=FakeClock())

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
    log = JsonlAuditLog(log_path, telemetry, max_bytes=1, clock=FakeClock())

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
    log = JsonlAuditLog(tmp_path / "missing" / "audit.jsonl", telemetry, clock=FakeClock())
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
    log = JsonlAuditLog(tmp_path / "data" / "audit.jsonl", telemetry, clock=FakeClock())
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
    log = JsonlAuditLog(log_path, telemetry, clock=FakeClock())

    with pytest.raises(AuditReadError) as raised:
        await log.tail(10)

    assert isinstance(raised.value.__cause__, OSError)
    assert "audit.jsonl" in str(raised.value)


# ------------------------------------------------------------------------------------------------
# A disk that hangs costs the log one thread for writing and one for reading, and no more.
#
# Every caller bounds its wait for the audit trail and gives up. Giving up does not free a worker
# thread that is stuck in the kernel, and the event loop's pool is shared with the key reload
# (which is what makes a revoked key stop working) and with the outbox. So a hang must never take
# more than the thread that is really stuck. The pool in these tests has TWO threads.
# ------------------------------------------------------------------------------------------------


async def _give_up(waiting: Sequence[asyncio.Future[Any]]) -> None:
    """What a caller's time limit does: cancel, and wait until the cancellation has arrived."""
    for future in waiting:
        future.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)


async def _something_else_gets_a_thread() -> bool:
    """Whether work that has nothing to do with the log still runs in the shared pool."""
    ran_in = await asyncio.wait_for(asyncio.to_thread(threading.get_ident), SOON_S)
    return ran_in != threading.get_ident()


@pytest.mark.usefixtures("small_pool")
async def test_writers_that_gave_up_on_a_hung_disk_hold_no_thread_and_never_write(
    log: JsonlAuditLog,
    log_path: Path,
    clock: FakeClock,
    hold: Hold,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at_fsync(monkeypatch, hold.here)
    stuck = asyncio.ensure_future(log.record(numbered(1)))
    assert await hold.reached()
    await _give_up([stuck])  # its caller has left; its thread is still in the kernel

    # The turn is the THREAD's to pass on, so these wait on the loop, not in the pool.
    later = [asyncio.ensure_future(log.record(numbered(number))) for number in range(2, 9)]
    await clock.settle()
    assert await _something_else_gets_a_thread(), "writes to a hung disk took the pool with them"
    await _give_up(later)

    hold.let_go()
    await log.record(numbered(9))
    assert disk.numbers_in(log_path) == [1, 9], "a caller told 'not written' was told the truth"


@pytest.mark.usefixtures("small_pool")
async def test_readers_that_gave_up_on_a_hung_disk_hold_no_thread(
    log: JsonlAuditLog, hold: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    await log.record(numbered(1))
    at_open_for_reading(monkeypatch, hold.here)
    readers = [asyncio.ensure_future(log.tail(5)) for _ in range(8)]
    assert await hold.reached()

    await _give_up(readers)

    assert await _something_else_gets_a_thread(), "eight reads took the pool with them"
    hold.let_go()
    assert numbers(await log.tail(5)) == [1]


async def test_a_write_that_fails_after_its_caller_left_passes_the_turn_on_without_a_fuss(
    log: JsonlAuditLog, clock: FakeClock, hold: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    fuss: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: fuss.append(context))
    at_fsync(monkeypatch, hold.here, then_fail=OSError(errno.EIO, "Input/output error"))
    abandoned = asyncio.ensure_future(log.record(numbered(1)))
    assert await hold.reached()
    await _give_up([abandoned])
    del abandoned  # as a caller drops the call it gave up on; asyncio complains once it is gone

    hold.let_go()
    with pytest.raises(AuditWriteError):  # it got its turn, so the stuck thread handed it on
        await asyncio.wait_for(log.record(numbered(2)), PATIENCE_S)

    gc.collect()
    await clock.settle()
    assert fuss == [], "asyncio complained about an error nobody had looked at"


async def test_when_no_thread_can_be_had_the_answer_is_an_error_and_the_turn_is_not_lost(
    log: JsonlAuditLog, telemetry: RecordingTelemetry, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_thread(*_: object) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(asyncio.get_running_loop(), "run_in_executor", no_thread)
        with pytest.raises(AuditWriteError) as not_written:
            await log.record(numbered(1, AuditKind.DECISION))
        with pytest.raises(AuditReadError) as not_read:
            await log.tail(5)

    assert isinstance(not_written.value.__cause__, RuntimeError)
    assert isinstance(not_read.value.__cause__, RuntimeError)
    [event] = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert event.fields == {"kind": AuditKind.DECISION, "error_type": "RuntimeError"}
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    # Had the failed call kept its turn, these two would wait for ever.
    await asyncio.wait_for(log.record(numbered(2)), PATIENCE_S)
    assert numbers(await asyncio.wait_for(log.tail(5), PATIENCE_S)) == [2]


# ------------------------------------------------------------------------------------------------
# Blocking file work stays off the event loop, and a cancelled caller leaves nothing half done.
#
# These tests hold a worker thread inside `fsync`, as a disk under load would, and let it go again.
# ------------------------------------------------------------------------------------------------


async def test_the_event_loop_keeps_running_while_the_disk_is_slow(
    log: JsonlAuditLog, hold: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_fsync(monkeypatch, hold.here)
    writing = asyncio.ensure_future(log.record(numbered(1)))

    # Had the write run on the loop, the loop would have been stuck until the write was over.
    assert await hold.reached()
    assert not writing.done(), "the loop got here while the write was still waiting for the disk"

    hold.let_go()
    await writing
    assert numbers(await log.tail(1)) == [1]


async def test_every_touch_of_the_file_happens_in_a_worker_thread(
    log: JsonlAuditLog, log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened_in: set[int] = set()
    real_open = Path.open

    def spying_open(self: Path, *args: Any, **kwargs: Any) -> IO[Any]:
        if self == log_path:
            opened_in.add(threading.get_ident())
        return cast("IO[Any]", real_open(self, *args, **kwargs))

    monkeypatch.setattr(Path, "open", spying_open)
    loop_thread = threading.get_ident()

    await log.record(numbered(1))
    assert opened_in, "the write opened the file"
    assert loop_thread not in opened_in

    opened_in.clear()
    await log.tail(1)
    assert opened_in, "the read opened the file"
    assert loop_thread not in opened_in


async def test_a_caller_cancelled_in_the_middle_of_its_line_leaves_a_whole_line(
    log: JsonlAuditLog,
    log_path: Path,
    telemetry: RecordingTelemetry,
    hold: Hold,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at_fsync(monkeypatch, hold.here)
    first = asyncio.ensure_future(log.record(numbered(1)))
    assert await hold.reached()

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.ensure_future(log.record(numbered(2)))
    hold.let_go()
    await second

    assert disk.numbers_in(log_path) == [1, 2], "the first line was finished before the second"
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0, "cancelled is not failed"
    assert telemetry.events == []

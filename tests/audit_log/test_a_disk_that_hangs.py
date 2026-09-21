"""A disk that hangs costs the log one thread for writing and one for reading, and no more.

Every caller bounds its wait for the audit trail and gives up. Giving up does not free a worker
thread that is stuck in the kernel, and the event loop's pool is shared with the key reload
(which is what makes a revoked key stop working) and with the outbox. So a hang must never take
more than the thread that is really stuck. The pool in these tests has TWO threads.
"""

from __future__ import annotations

import asyncio
import errno
import gc
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from haso_house.audit import AuditReadError, JsonlAuditLog
from haso_house.domain.audit import AuditKind
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.held import PATIENCE_S, SOON_S, Hold, at_fsync, at_open_for_reading
from tests.audit_log.records import numbered, numbers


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

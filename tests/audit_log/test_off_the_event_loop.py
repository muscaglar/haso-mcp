"""Blocking file work stays off the event loop, and a cancelled caller leaves nothing half done.

These tests hold a worker thread inside `fsync`, as a disk under load would, and let it go again.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import IO, Any, cast

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.held import Hold, at_fsync
from tests.audit_log.records import numbered, numbers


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

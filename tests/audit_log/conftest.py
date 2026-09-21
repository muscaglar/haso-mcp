"""Fixtures for the JSONL audit log: a log over a file in `tmp_path`, on a fake clock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.held import Checkpoint, Hold
from tests.audit_log.records import numbered


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


@pytest.fixture
def log(log_path: Path, telemetry: RecordingTelemetry, clock: FakeClock) -> JsonlAuditLog:
    return JsonlAuditLog(log_path, telemetry, clock=clock)


@pytest.fixture
async def line_size(tmp_path: Path) -> int:
    """How many bytes one `numbered` record takes in a file, measured rather than assumed."""
    probe = tmp_path / "probe" / "audit.jsonl"
    disk.make_directory(probe.parent)
    await JsonlAuditLog(probe, RecordingTelemetry()).record(numbered(1))
    return disk.size(probe)


@pytest.fixture
def hold() -> Iterator[Hold]:
    """A point to stop a worker thread at. Whatever a test forgot to let go is let go here."""
    held = Hold()
    yield held
    held.close()


@pytest.fixture
def checkpoint() -> Iterator[Checkpoint]:
    """A point a test can wait for a worker thread to arrive at, without stopping it there."""
    passed = Checkpoint()
    yield passed
    passed.close()


@pytest.fixture
async def small_pool(hold: Hold) -> AsyncIterator[None]:
    """Give the event loop a shared pool of TWO threads, so that a thread that leaks shows."""
    pool = ThreadPoolExecutor(max_workers=2)
    asyncio.get_running_loop().set_default_executor(pool)
    yield
    hold.let_go()
    pool.shutdown(wait=True)

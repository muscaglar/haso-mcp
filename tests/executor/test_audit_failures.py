"""When the EXECUTION record cannot be written, the report of what changed stands all the same."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace

import pytest

from haso_house.domain.approved import ApprovalMinter
from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.executor import Executor
from haso_house.ports.stores import AuditSink
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import approval_authority, approved_action
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.executor.rig import (
    ATTIC,
    KITCHEN_LIGHTS,
    TWELVE_LIGHTS,
    AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError,
    StubCaller,
    bench,
    lights_on,
    report_of,
    witnessed,
)

CEILING, COUNTER, _ = KITCHEN_LIGHTS


async def test_a_record_that_cannot_be_written_leaves_the_report_unchanged() -> None:
    rig, twin = bench(), bench()
    rig.audit.failing = True
    action = approved_action(rig.minter, lights_on(CEILING, ATTIC))

    report = await rig.executor.execute(action)

    expected = await twin.executor.execute(approved_action(twin.minter, lights_on(CEILING, ATTIC)))
    assert report == expected
    assert rig.state_of(CEILING) == "on"
    assert rig.audit.records == []
    assert len(rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)) == 1


async def test_a_failure_the_sink_reports_itself_is_not_reported_a_second_time() -> None:
    rig = bench()
    rig.audit.failing = True

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING)))

    assert rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED) == []
    assert rig.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0


async def test_a_report_whose_record_failed_is_still_the_answer_to_a_retry() -> None:
    rig = bench()
    rig.audit.failing = True
    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING)))
    rig.audit.failing = False

    again = await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING)))

    assert again.replayed
    assert len(rig.link.service_calls) == 1
    assert rig.audit.records == []


class _StalledSink:
    """An audit sink whose disk does not answer until `release` is called."""

    def __init__(self) -> None:
        self._released = asyncio.Event()
        self.abandoned = 0

    async def record(self, record: AuditRecord) -> None:
        del record
        try:
            await self._released.wait()
        except asyncio.CancelledError:
            self.abandoned += 1
            raise

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        del limit
        return ()

    def release(self) -> None:
        self._released.set()


class _BrokenSink:
    """An audit sink that breaks its port: it raises something that is no `AuditWriteError`."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    async def record(self, record: AuditRecord) -> None:
        del record
        raise self._error

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        del limit
        return ()


@dataclass(slots=True)
class _Desk:
    """An executor over a scripted caller and a sink of the test's choosing."""

    executor: Executor
    minter: ApprovalMinter
    clock: FakeClock
    caller: StubCaller
    telemetry: RecordingTelemetry

    @classmethod
    def over(cls, sink: AuditSink, *, every_call_takes: float = 0.0) -> _Desk:
        clock, telemetry = FakeClock(), RecordingTelemetry()
        caller = StubCaller(clock, every_call_takes=every_call_takes)
        seal, minter = approval_authority()
        executor = Executor(caller, seal, sink, clock, telemetry)
        return cls(executor, minter, clock, caller, telemetry)


@pytest.fixture
async def stalled() -> AsyncGenerator[_StalledSink]:
    """A sink that never answers DURING the test.

    It answers afterwards, so that a run a failing test leaves behind can end when the event loop
    cancels it: such a test then fails instead of hanging on a clock nobody advances any more.
    """
    sink = _StalledSink()
    yield sink
    sink.release()


async def test_a_sink_that_never_answers_holds_a_run_for_two_seconds_and_no_longer(
    stalled: _StalledSink,
) -> None:
    desk = _Desk.over(stalled)
    running = asyncio.ensure_future(
        desk.executor.execute(approved_action(desk.minter, lights_on(CEILING)))
    )

    await desk.clock.advance(1.9)
    still_waiting_for_the_sink = not running.done()
    await desk.clock.advance(0.1)

    assert still_waiting_for_the_sink
    assert report_of(running).executed_ids == (CEILING,)
    assert stalled.abandoned == 1
    (failed,) = desk.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.level is LogLevel.ERROR
    assert failed.fields == {"kind": AuditKind.EXECUTION, "error_type": "TimeoutError"}
    assert desk.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert desk.clock.sleepers == 0


async def test_the_worst_run_is_over_in_seventeen_seconds(stalled: _StalledSink) -> None:
    """Twelve dead entities and a dead disk: 15 s of calls, then 2 s for the record."""
    desk = _Desk.over(stalled, every_call_takes=3600.0)
    running = asyncio.ensure_future(desk.executor.execute(witnessed(desk.minter, *TWELVE_LIGHTS)))

    await desk.clock.advance(16.9)
    still_running = not running.done()
    await desk.clock.advance(0.1)

    assert still_running
    report = report_of(running)
    assert report.failed_ids == TWELVE_LIGHTS
    assert (report.finished_at - report.started_at).total_seconds() == 15.0


async def test_a_sink_error_the_port_does_not_declare_leaves_the_report_unchanged() -> None:
    desk = _Desk.over(_BrokenSink(RuntimeError("the writer thread is gone")))
    twin = bench(StubCaller(desk.clock), clock=desk.clock)

    report = await desk.executor.execute(approved_action(desk.minter, lights_on(CEILING, COUNTER)))
    again = await desk.executor.execute(approved_action(desk.minter, lights_on(CEILING, COUNTER)))

    expected = await twin.executor.execute(
        approved_action(twin.minter, lights_on(CEILING, COUNTER))
    )
    assert report == expected
    assert again == replace(report, replayed=True)
    assert desk.caller.finished == [CEILING, COUNTER]
    (failed,) = desk.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.level is LogLevel.ERROR
    assert failed.fields == {"kind": AuditKind.EXECUTION, "error_type": "RuntimeError"}
    assert desk.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert desk.telemetry.last(MetricName.EXECUTOR_DURATION) == 0.0
    finished = desk.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert [event.fields["replayed"] for event in finished] == [False, True]


async def test_an_undeclared_sink_error_is_still_logged_when_the_caller_has_hung_up() -> None:
    desk = _Desk.over(_BrokenSink(RuntimeError("the writer thread is gone")), every_call_takes=1.0)
    caller = asyncio.ensure_future(
        desk.executor.execute(approved_action(desk.minter, lights_on(CEILING)))
    )
    await desk.clock.settle()

    caller.cancel()
    await desk.clock.advance(1)
    closing = asyncio.ensure_future(desk.executor.aclose())
    await desk.clock.settle()

    assert caller.cancelled()
    assert closing.done()
    assert len(desk.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)) == 1
    (finished,) = desk.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.fields["executed"] == 1
    (run,) = desk.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    assert run.error_type is None


async def test_the_class_name_of_a_sink_error_is_logged_only_if_it_is_a_short_token() -> None:
    error = AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError()
    desk = _Desk.over(_BrokenSink(error))

    report = await desk.executor.execute(approved_action(desk.minter, lights_on(CEILING)))

    assert report.executed_ids == (CEILING,)
    (failed,) = desk.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.fields["error_type"] == "unknown_error"

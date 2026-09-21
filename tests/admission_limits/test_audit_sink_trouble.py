"""An audit sink in trouble: `conclude` still answers, in bounded time, and loses no tally.

The two seconds are written as a literal, never computed from the module's own constant: a test
that scales with the figure cannot notice it change.
"""

from __future__ import annotations

import asyncio
from enum import Enum, auto

import pytest

from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import call_context
from haso_house.testing.elm_cottage import kitchen_node, lounge_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_guard import OpenLimiter
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.usecases.admission import AUDIT_WRITE_LIMIT_S, Admission

SPOKEN = "turn on the kitchen ceiling light"
ACT = call_context(kitchen_node(), EntryPoint.ACT)
LOUNGE_HELLO = call_context(lounge_node(), EntryPoint.NODE_HELLO)  # `ok` writes no record itself
LIMITED = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})


class Trouble(Enum):
    NONE = auto()
    FAILS = auto()  # the disk is full: the sink reports it and raises AuditWriteError
    BROKEN = auto()  # a bug in a sink: some other exception
    HANGS = auto()  # the disk never answers: `record` waits until it is cancelled


class TroubledAuditSink:
    """An audit sink a test can break and heal. No shared double can hang or raise a bug."""

    def __init__(self, trouble: Trouble = Trouble.NONE) -> None:
        self.trouble = trouble
        self.records: list[AuditRecord] = []
        self.attempts = 0
        self.waiting = 0
        self.cancelled = 0

    async def record(self, record: AuditRecord) -> None:
        self.attempts += 1
        if self.trouble is Trouble.FAILS:
            raise AuditWriteError("no space left on device")
        if self.trouble is Trouble.BROKEN:
            raise RuntimeError(f"cannot schedule new futures after shutdown: {record.text}")
        if self.trouble is Trouble.HANGS:
            self.waiting += 1
            try:
                await asyncio.Event().wait()
            finally:
                self.waiting -= 1
                self.cancelled += 1
        self.records.append(record)

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        return tuple(self.records[-limit:])

    def counts(self, reason: ReasonCode = ReasonCode.RATE_LIMITED) -> list[int | None]:
        return [record.count for record in self.records if record.reason is reason]


@pytest.fixture
def sink() -> TroubledAuditSink:
    return TroubledAuditSink()


@pytest.fixture
def guard(clock: FakeClock, telemetry: RecordingTelemetry, sink: TroubledAuditSink) -> Admission:
    return Admission(OpenLimiter(), sink, clock, telemetry)


async def refuse(guard: Admission, ctx: CallContext, times: int) -> None:
    for _ in range(times):
        await guard.conclude(ctx, LIMITED, 0.0)


async def finish(concluding: asyncio.Future[ToolEnvelope]) -> None:
    """End a test's task whatever happened, so a failing test fails instead of hanging."""
    concluding.cancel()
    await asyncio.gather(concluding, return_exceptions=True)


def test_the_audit_wait_is_two_seconds() -> None:
    assert AUDIT_WRITE_LIMIT_S == 2.0


async def test_conclude_never_raises_when_the_audit_trail_cannot_be_written(
    guard: Admission, sink: TroubledAuditSink, telemetry: RecordingTelemetry
) -> None:
    sink.trouble = Trouble.FAILS
    answer = ToolEnvelope.ok()

    assert await guard.conclude(ACT, answer, 0.0, tainted=False) is answer

    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.OK) == 1
    assert len(telemetry.events_named(LogEvent.TOOL_CALL_FINISHED)) == 1
    # The durable sink logs and counts its own failures; the guard must not report them twice.
    assert telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED) == []
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0


async def test_conclude_never_raises_whatever_a_sink_raises_and_reports_it_by_type_only(
    guard: Admission, sink: TroubledAuditSink, telemetry: RecordingTelemetry
) -> None:
    sink.trouble = Trouble.BROKEN
    answer = ToolEnvelope.ok(detail={"changed": ["light.kitchen_ceiling"]})
    ctx = call_context(kitchen_node(), EntryPoint.HANDLE_UTTERANCE)

    # The light is already on: a sink's bug must not turn that answer into a crash.
    assert await guard.conclude(ctx, answer, 0.0, tainted=False, text=SPOKEN) is answer

    (failed,) = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.level is LogLevel.ERROR
    assert failed.fields == {"kind": AuditKind.TOOL_CALL, "error_type": "RuntimeError"}
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert "kitchen ceiling" not in repr(telemetry.events), "the error's message quoted the words"


async def test_an_audit_sink_that_hangs_delays_the_answer_by_two_seconds_and_no_longer(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    sink.trouble = Trouble.HANGS
    answer = ToolEnvelope.ok()

    concluding = asyncio.ensure_future(guard.conclude(ACT, answer, 0.0))
    try:
        await clock.advance(1.9)
        assert not concluding.done()
        assert sink.waiting == 1
        await clock.advance(0.1)

        assert concluding.done(), "the answer must not wait for a disk that never answers"
        assert concluding.result() is answer
    finally:
        await finish(concluding)
    assert (sink.waiting, sink.cancelled) == (0, 1), "the write was cancelled, nothing is left"
    (failed,) = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.level is LogLevel.ERROR
    assert failed.fields == {"kind": AuditKind.TOOL_CALL, "error_type": "TimeoutError"}
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1


async def test_a_caller_that_hangs_up_during_the_write_leaves_nothing_behind(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    sink.trouble = Trouble.HANGS

    concluding = asyncio.ensure_future(guard.conclude(ACT, ToolEnvelope.ok(), 0.0))
    await clock.settle()
    concluding.cancel()

    with pytest.raises(asyncio.CancelledError):
        await concluding
    assert (sink.waiting, sink.cancelled) == (0, 1)
    assert clock.sleepers == 0
    assert telemetry.total(MetricName.TOOL_CALLS) == 1, "the call was counted before the write"
    assert telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED) == []


async def test_overdue_tallies_share_the_two_seconds_of_the_call_that_writes_them(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    limited_tools = (EntryPoint.ACT, EntryPoint.FIND, EntryPoint.OUTBOX_ACK)  # three buckets
    for node in (kitchen_node(), lounge_node()):
        for tool in limited_tools:
            await refuse(guard, call_context(node, tool), 2)  # one on record, one tallied
    await clock.advance(60)
    sink.trouble = Trouble.HANGS  # six tallies are overdue, and now the disk stalls
    answer = ToolEnvelope.ok()

    concluding = asyncio.ensure_future(guard.conclude(ACT, answer, clock.monotonic()))
    try:
        await clock.advance(2)
        assert concluding.done(), "one wait for the whole call, not one for each of seven records"
        assert concluding.result() is answer
    finally:
        await finish(concluding)
    assert len(telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)) == 1
    assert (sink.waiting, clock.sleepers) == (0, 0)

    sink.trouble = Trouble.NONE
    await clock.advance(60)
    await guard.conclude(LOUNGE_HELLO, ToolEnvelope.ok(), clock.monotonic())
    on_record_at_once, put_back_and_written_now = [1] * 6, [1] * 6
    assert sink.counts() == on_record_at_once + put_back_and_written_now


async def test_a_tally_is_not_lost_when_the_caller_that_was_writing_it_hangs_up(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock
) -> None:
    await refuse(guard, ACT, 10)
    assert sink.counts() == [1]
    await clock.advance(60)
    sink.trouble = Trouble.HANGS

    concluding = asyncio.ensure_future(guard.conclude(LOUNGE_HELLO, ToolEnvelope.ok(), 0.0))
    await clock.settle()
    assert sink.waiting == 1, "the lounge's heartbeat is writing the kitchen's tally"
    concluding.cancel()
    with pytest.raises(asyncio.CancelledError):
        await concluding

    sink.trouble = Trouble.NONE
    await clock.advance(60)
    await guard.conclude(LOUNGE_HELLO, ToolEnvelope.ok(), 0.0)
    assert sink.counts() == [1, 9], "ten refusals, each in exactly one record's count"


async def test_a_tally_whose_write_fails_is_carried_by_the_next_record(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock
) -> None:
    await refuse(guard, ACT, 5)
    await clock.advance(60)
    sink.trouble = Trouble.FAILS
    await guard.conclude(LOUNGE_HELLO, ToolEnvelope.ok(), 0.0)  # tries the tally of four, fails
    sink.trouble = Trouble.NONE

    await clock.advance(10)
    await refuse(guard, ACT, 1)
    assert sink.counts() == [1], "the failed attempt opened a new minute: this one is tallied"

    await clock.advance(50)
    await refuse(guard, ACT, 1)
    assert sink.counts() == [1, 6], "seven refusals in all: 1, then the 4 that failed + 1 + 1"


async def test_a_broken_disk_sees_one_attempt_a_minute_and_the_refusals_are_counted_later(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock
) -> None:
    sink.trouble = Trouble.FAILS
    await refuse(guard, ACT, 100)
    assert sink.attempts == 1, "a flood must not become a flood of failing writes either"

    sink.trouble = Trouble.NONE
    await clock.advance(60)
    await refuse(guard, ACT, 1)
    assert sink.counts() == [101]


async def test_a_record_that_timed_out_is_counted_under_the_refusal_that_came_meanwhile(
    guard: Admission, sink: TroubledAuditSink, clock: FakeClock
) -> None:
    sink.trouble = Trouble.HANGS
    first = call_context(kitchen_node(), EntryPoint.ACT, request_id="first")
    second = call_context(kitchen_node(), EntryPoint.ACT, request_id="second")

    concluding = asyncio.ensure_future(guard.conclude(first, LIMITED, 0.0))
    try:
        await clock.advance(1)
        await guard.conclude(second, LIMITED, 0.0)  # tallied while the first is still writing
        await clock.advance(1)
        assert concluding.done()
    finally:
        await finish(concluding)

    sink.trouble = Trouble.NONE
    await clock.advance(60)
    await guard.conclude(LOUNGE_HELLO, ToolEnvelope.ok(), 0.0)
    (record,) = sink.records
    assert (record.count, record.request_id) == (2, "second"), "it describes the latest refusal"

"""The auth journal with its audit sink in trouble: nothing raises, nothing waits, no count is lost.

The answer was sent before the journal heard of it, so a sink that fails, hangs or raises can
neither change it nor hold the request for long. What the trail could not take now, it carries
later: a count leaves its tally only when its record reached the trail.
"""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.audit import AuditKind
from haso_house.domain.entry_points import Mount
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import AuthFailure
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.auth_journal import AUDIT_WRITE_LIMIT_S, AuthJournal
from tests.http_gate.sinks import TroubledSink

WINDOW_S = 60.0


@pytest.fixture
def sink() -> TroubledSink:
    return TroubledSink()


@pytest.fixture
def journal(sink: TroubledSink, clock: FakeClock, telemetry: RecordingTelemetry) -> AuthJournal:
    return AuthJournal(sink, clock, telemetry)


async def fail(journal: AuthJournal, times: int) -> None:
    for _ in range(times):
        await journal.report(Mount.VOICE, AuthFailure.UNKNOWN_KEY, None)


def write_failures(telemetry: RecordingTelemetry) -> list[dict[str, object]]:
    return [dict(line.fields) for line in telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)]


async def test_an_audit_write_that_fails_is_given_up_without_a_sound(
    journal: AuthJournal, sink: TroubledSink, telemetry: RecordingTelemetry
) -> None:
    sink.error = AuditWriteError("the disk is full")

    await fail(journal, 1)

    assert sink.records == []
    assert len(telemetry.events_named(LogEvent.AUTH_FAILED)) == 1
    assert telemetry.total(MetricName.AUTH_FAILURES) == 1
    assert telemetry.at_or_above(LogLevel.ERROR) == [], "the sink reports its own failures"


async def test_a_count_whose_record_could_not_be_written_is_carried_by_the_next_record(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock
) -> None:
    sink.error = AuditWriteError("the disk is full")
    await fail(journal, 3)
    sink.error = None

    await fail(journal, 1)
    assert sink.counts == [], "the window the failed attempt opened is still open"
    await clock.advance(WINDOW_S)
    await fail(journal, 1)

    assert sink.counts == [5], "every failure is in a count, the three the disk refused too"


async def test_a_sink_in_trouble_sees_one_attempt_a_window_and_not_one_per_failure(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock
) -> None:
    sink.error = AuditWriteError("the disk is full")

    await fail(journal, 10)
    assert sink.started == 1

    await clock.advance(WINDOW_S)
    await fail(journal, 10)
    assert sink.started == 2


async def test_a_sink_that_raises_anything_else_is_reported_by_type_and_report_does_not_raise(
    journal: AuthJournal, sink: TroubledSink, telemetry: RecordingTelemetry, clock: FakeClock
) -> None:
    sink.error = OSError("cannot write elm-cottage/audit.jsonl")

    await fail(journal, 2)

    assert write_failures(telemetry) == [{"kind": AuditKind.AUTH, "error_type": "OSError"}]
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert "audit.jsonl" not in repr(telemetry.events), "an error message could quote a record"

    sink.error = None
    await clock.advance(WINDOW_S)
    await journal.observe(None, 200, False, None)
    assert sink.counts == [2], "and the two failures are on record once the sink works again"


async def test_an_audit_write_that_hangs_is_given_up_after_two_seconds_and_reported(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    sink.stalled = True

    report = asyncio.ensure_future(fail(journal, 1))
    await clock.advance(1.9)
    assert not report.done()
    await clock.advance(0.1)
    assert report.done(), "given up after two seconds, on virtual time"
    await report

    assert write_failures(telemetry) == [{"kind": AuditKind.AUTH, "error_type": "TimeoutError"}]
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1
    assert (sink.started, sink.cancelled) == (1, 1)
    assert clock.sleepers == 0, "nothing is left running"


async def test_the_count_of_a_flood_survives_a_write_that_timed_out(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock
) -> None:
    await fail(journal, 300)
    sink.stalled = True
    await clock.advance(WINDOW_S)

    late = asyncio.ensure_future(fail(journal, 1))  # carries the 299 that were only tallied
    await clock.advance(AUDIT_WRITE_LIMIT_S)
    await late
    assert sink.counts == [1]

    sink.stalled = False
    await clock.advance(WINDOW_S)
    await journal.observe(Mount.VOICE, 200, True, None)

    assert sink.counts == [1, 300], "the flood is on record, exactly when its count matters"


async def test_a_count_that_comes_back_joins_the_failure_that_arrived_while_it_was_away(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock
) -> None:
    sink.stalled = True
    first = asyncio.ensure_future(fail(journal, 1))  # hangs in its write
    await clock.advance(1.0)
    await fail(journal, 1)  # same kind, inside the window: only tallied
    latest = clock.now()
    await clock.advance(AUDIT_WRITE_LIMIT_S - 1.0)
    await first

    sink.stalled = False
    await journal.flush()

    (record,) = sink.records
    assert (record.count, record.at) == (2, latest), "one record for both, describing the latest"


async def test_one_answer_waits_two_seconds_in_all_however_many_tallies_are_overdue(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    kinds = [(mount, failure) for mount in Mount for failure in AuthFailure]
    for mount, failure in kinds * 2:
        await journal.report(mount, failure, None)
    assert sink.counts == [1] * 15, "fifteen kinds of failure, and one more of each is tallied"
    sink.stalled = True
    await clock.advance(WINDOW_S)

    heartbeat = asyncio.ensure_future(journal.observe(Mount.VOICE, 200, True, None))
    await clock.advance(1.9)
    assert not heartbeat.done()
    await clock.advance(0.1)
    assert heartbeat.done(), "two seconds for the whole batch, not two seconds a record"
    await heartbeat

    assert len(write_failures(telemetry)) == 1, "one stalled disk, one report of it"
    assert sink.started == 15 + 1, "the rest of the batch was not even tried"

    sink.stalled = False
    await clock.advance(WINDOW_S)
    await journal.observe(Mount.VOICE, 200, True, None)
    assert sink.counts == [1] * 30, "none of the fifteen tallies was lost"


async def test_a_cancelled_report_leaves_no_write_and_no_timer_behind_and_keeps_its_count(
    journal: AuthJournal, sink: TroubledSink, clock: FakeClock
) -> None:
    sink.stalled = True
    report = asyncio.ensure_future(fail(journal, 1))
    await clock.settle()

    report.cancel()
    with pytest.raises(asyncio.CancelledError):
        await report

    assert (sink.started, sink.cancelled) == (1, 1)
    assert clock.sleepers == 0

    sink.stalled = False
    await journal.flush()
    assert sink.counts == [1], "the failure whose write was cancelled is on record after all"

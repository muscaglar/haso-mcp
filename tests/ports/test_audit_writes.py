"""The bounded audit write and the burst coalescer every caller of `AuditSink.record` shares."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from haso_house.domain import AuditKind, AuditRecord, ReasonCode
from haso_house.ports import (
    AUDIT_WRITE_LIMIT_S,
    AuditCoalescer,
    AuditWriteError,
    LogEvent,
    MetricName,
    Outgoing,
    record_all_within,
    record_within,
)
from haso_house.testing import ELM_EPOCH, FakeClock, InMemoryAuditSink, RecordingTelemetry

WINDOW_S = 60.0
RECORD = AuditRecord(at=ELM_EPOCH, kind=AuditKind.AUTH)


class _Sink(InMemoryAuditSink):
    """A sink that raises `error`, or hangs, for the records whose turn is in `bad_turns`."""

    def __init__(self, error: Exception | None, bad_turns: frozenset[int]) -> None:
        super().__init__()
        self._error = error
        self._bad_turns = bad_turns
        self._turn = 0

    async def record(self, record: AuditRecord) -> None:
        self._turn += 1
        if self._turn in self._bad_turns:
            if self._error is not None:
                raise self._error
            await asyncio.Event().wait()
        await super().record(record)


def _lost(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    events = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == len(events)
    return [(event.fields["kind"], event.fields["error_type"]) for event in events]


async def test_a_record_that_lands_is_on_the_trail_and_nothing_is_reported() -> None:
    sink, telemetry = InMemoryAuditSink(), RecordingTelemetry()

    assert await record_within(sink, RECORD, FakeClock(), telemetry)

    assert sink.records == [RECORD]
    assert _lost(telemetry) == []


@pytest.mark.parametrize(
    ("error", "reported"),
    [
        (AuditWriteError("disk full"), []),  # the sink has reported it itself
        (OSError("from a worker thread"), [(AuditKind.AUTH, "OSError")]),
    ],
)
async def test_a_failed_write_is_false_and_reported_once_by_whoever_knows(
    error: Exception, reported: list[tuple[object, object]]
) -> None:
    telemetry = RecordingTelemetry()

    assert not await record_within(_Sink(error, frozenset({1})), RECORD, FakeClock(), telemetry)

    assert _lost(telemetry) == reported


async def test_a_hung_sink_costs_the_limit_and_is_reported_as_a_timeout() -> None:
    clock, telemetry = FakeClock(), RecordingTelemetry()
    write = asyncio.ensure_future(
        record_within(_Sink(None, frozenset({1})), RECORD, clock, telemetry)
    )

    await clock.advance(AUDIT_WRITE_LIMIT_S - 0.1)
    assert not write.done()
    await clock.advance(0.1)

    assert write.done(), "the wait is not bounded"
    assert write.result() is False
    assert _lost(telemetry) == [(AuditKind.AUTH, "TimeoutError")]


def test_a_burst_becomes_its_first_record_and_one_count_a_window() -> None:
    tallies = AuditCoalescer[str](WINDOW_S)

    first = tallies.offer("k", RECORD, now=0.0)
    assert first == Outgoing(replace(RECORD, count=1), "k")
    assert tallies.offer("k", RECORD, now=1.0) is None
    assert tallies.offer("k", RECORD, now=2.0) is None

    assert tallies.due(now=59.9) == []
    assert [item.record.count for item in tallies.due(now=60.0)] == [2]
    # The hand-over opened a new window; it closes empty and is forgotten.
    assert tallies.due(now=120.0) == []
    assert tallies.offer("k", RECORD, now=121.0) is not None


def test_an_open_window_is_handed_over_only_on_request() -> None:
    tallies = AuditCoalescer[str](WINDOW_S)
    tallies.offer("k", RECORD, now=0.0)
    tallies.offer("k", RECORD, now=1.0)

    assert tallies.due(now=2.0) == []
    assert [item.record.count for item in tallies.due(now=2.0, even_open=True)] == [1]


def test_a_count_that_was_put_back_rides_on_the_next_record_of_its_key() -> None:
    tallies = AuditCoalescer[str](WINDOW_S)
    first = tallies.offer("k", RECORD, now=0.0)
    assert first is not None

    tallies.put_back(first, now=0.0)
    tallies.put_back(Outgoing(RECORD), now=0.0)  # stands for itself only: nothing to give back
    assert [item.record.count for item in tallies.due(now=WINDOW_S)] == [1]

    # A later record that is already waiting describes them all; the lost count joins it.
    latest = replace(RECORD, reason=ReasonCode.RATE_LIMITED)
    assert tallies.offer("k", latest, now=WINDOW_S + 1) is None
    tallies.put_back(first, now=WINDOW_S + 1)
    assert [item.record for item in tallies.due(now=WINDOW_S + 2, even_open=True)] == [
        replace(latest, count=2)
    ]


def test_a_burst_that_outlasts_its_window_carries_its_count_onto_the_next_record() -> None:
    # Nobody asked for what was due (the flusher was busy): the next record of the key opens a
    # new window and takes the closed one's count along, itself included.
    tallies = AuditCoalescer[str](WINDOW_S)
    for second in range(4):
        tallies.offer("k", RECORD, now=float(second))

    late = tallies.offer("k", RECORD, now=WINDOW_S + 5)

    assert late is not None
    assert late.record.count == 4, "three that were only tallied, and this one"
    assert tallies.due(now=10 * WINDOW_S) == [], "and none of them is counted a second time"


async def test_the_summary_of_a_burst_whose_write_hangs_lands_later_with_its_whole_count() -> None:
    # Ten failed log-ins in ten seconds, and a disk that struggles exactly then: whoever sizes
    # the attack from the trail must read 1 + 9, not 1 + 1.
    clock, telemetry = FakeClock(), RecordingTelemetry()
    tallies = AuditCoalescer[str](WINDOW_S)
    sink = _Sink(None, frozenset({2}))
    first = [item for second in range(10) if (item := tallies.offer("k", RECORD, float(second)))]
    await record_all_within(sink, first, tallies, clock, telemetry)
    summary = tallies.due(now=WINDOW_S)
    assert [item.record.count for item in summary] == [9]

    hung = asyncio.ensure_future(record_all_within(sink, summary, tallies, clock, telemetry))
    await clock.advance(AUDIT_WRITE_LIMIT_S)
    assert hung.done()
    assert [record.count for record in sink.records] == [1], "the summary is not on the trail"

    await record_all_within(sink, tallies.due(now=10 * WINDOW_S), tallies, clock, telemetry)

    assert [record.count for record in sink.records] == [1, 9]
    assert _lost(telemetry) == [(AuditKind.AUTH, "TimeoutError")]


async def test_a_batch_shares_one_wait_and_every_lost_count_goes_back() -> None:
    clock, telemetry = FakeClock(), RecordingTelemetry()
    tallies = AuditCoalescer[str](WINDOW_S)
    sink = _Sink(None, frozenset({2, 3}))
    batch: list[Outgoing[str]] = [Outgoing(RECORD)]
    batch += [item for key in "ab" if (item := tallies.offer(key, RECORD, 0.0))]

    write = asyncio.ensure_future(record_all_within(sink, batch, tallies, clock, telemetry))
    await clock.advance(AUDIT_WRITE_LIMIT_S)

    assert write.done(), "one wait for the whole batch, not one per hung record"
    assert sink.records == [RECORD]
    assert _lost(telemetry) == [(AuditKind.AUTH, "TimeoutError")]
    assert [item.key for item in tallies.due(clock.monotonic() + WINDOW_S)] == ["a", "b"]


async def test_a_record_the_sink_refuses_gives_its_count_back_and_the_rest_is_written() -> None:
    clock, telemetry = FakeClock(), RecordingTelemetry()
    tallies = AuditCoalescer[str](WINDOW_S)
    sink = _Sink(AuditWriteError("disk full"), frozenset({1}))
    refused = tallies.offer("a", RECORD, 0.0)
    assert refused is not None

    await record_all_within(sink, [refused, Outgoing(RECORD)], tallies, clock, telemetry)
    await record_all_within(sink, [], tallies, clock, telemetry)

    assert sink.records == [RECORD]
    assert _lost(telemetry) == []
    assert [item.record.count for item in tallies.due(WINDOW_S)] == [1]


async def test_a_caller_that_hangs_up_is_cancelled_and_still_loses_no_count() -> None:
    clock, tallies = FakeClock(), AuditCoalescer[str](WINDOW_S)
    item = tallies.offer("a", RECORD, 0.0)
    assert item is not None
    write = asyncio.ensure_future(
        record_all_within(_Sink(None, frozenset({1})), [item], tallies, clock, RecordingTelemetry())
    )
    await clock.settle()

    write.cancel()
    with pytest.raises(asyncio.CancelledError):
        await write

    assert [lost.record.count for lost in tallies.due(WINDOW_S)] == [1]

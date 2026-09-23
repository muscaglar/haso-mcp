"""The bounded audit write every caller of `AuditSink.record` shares.

The burst coalescer beside it is tested through its two users: `tests/admission_limits/` and
`tests/http_gate/`.
"""

from __future__ import annotations

import asyncio

from haso_house.domain import AuditKind, AuditRecord
from haso_house.ports import AUDIT_WRITE_LIMIT_S, LogEvent, MetricName, record_within
from haso_house.testing import ELM_EPOCH, FakeClock, InMemoryAuditSink, RecordingTelemetry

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

"""Floods by a looping or stolen key, through the REAL limiter behind the real guard.

Whatever a key does, the audit trail gains a bounded number of records a minute, while the
metrics still count every call.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.audit import AuditRecord
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.scopes import Scope
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.ratelimit import TokenBucketLimiter
from haso_house.testing.builders import call_context, voice_client
from haso_house.testing.elm_cottage import kitchen_node, lounge_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.usecases.admission import Admission

ACT = call_context(kitchen_node(), EntryPoint.ACT, request_id="act")


@pytest.fixture
def sink() -> InMemoryAuditSink:
    return InMemoryAuditSink()


@pytest.fixture
def guard(clock: FakeClock, telemetry: RecordingTelemetry, sink: InMemoryAuditSink) -> Admission:
    return Admission(TokenBucketLimiter(clock, telemetry), sink, clock, telemetry)


def limited(records: list[AuditRecord]) -> list[AuditRecord]:
    return [record for record in records if record.reason is ReasonCode.RATE_LIMITED]


async def test_forty_calls_in_a_minute_leave_one_rate_limited_record_with_a_count(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    for _ in range(40):
        refusal = guard.admit(ACT)
        await guard.conclude(ACT, refusal or ToolEnvelope.ok(), clock.monotonic())

    assert len(sink.records) == 31
    assert [record.count for record in limited(sink.records)] == [1]

    await clock.advance(60)
    assert guard.admit(ACT) is None, "a minute later the bucket is full again"
    await guard.conclude(ACT, ToolEnvelope.ok(), clock.monotonic())

    assert [record.count for record in limited(sink.records)] == [1, 9]
    assert telemetry.total(MetricName.RATE_LIMITED) == 10
    assert telemetry.total(MetricName.TOOL_CALLS) == 41


async def test_a_key_without_the_scope_cannot_flood_the_trail_by_reading_what_it_may_not(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    unscoped = replace(kitchen_node(), scopes=frozenset({Scope.HOUSE_ACT, Scope.NODE_SELF}))
    read = call_context(unscoped, EntryPoint.RESOURCE_CONTEXT, request_id="persona")

    for _ in range(1000):  # `resources/read house://persona` in a loop: refused, and free
        refusal = guard.admit(read)
        assert refusal is not None
        assert refusal.reason is ReasonCode.SCOPE_MISSING
        await guard.conclude(read, refusal, clock.monotonic())

    assert [(r.reason, r.count) for r in sink.records] == [(ReasonCode.SCOPE_MISSING, 1)]
    refused = {"tool": EntryPoint.RESOURCE_CONTEXT, "reason": ReasonCode.SCOPE_MISSING}
    assert telemetry.total(MetricName.TOOL_REFUSALS, **refused) == 1000, "metrics see each one"
    assert telemetry.total(MetricName.RATE_LIMITED) == 0
    for _ in range(60):  # not one of the thousand cost a token: the read bucket is still full
        assert guard.admit(call_context(kitchen_node(), EntryPoint.FIND)) is None

    await clock.advance(60)
    await guard.conclude(call_context(lounge_node(), EntryPoint.FIND), ToolEnvelope.ok(), 0.0)

    flood = [r for r in sink.records if r.reason is ReasonCode.SCOPE_MISSING]
    assert [r.count for r in flood] == [1, 999], "every refusal is in exactly one record's count"
    assert flood[1].request_id == "persona"


async def test_a_suspended_client_cannot_flood_the_trail_either(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    retired = voice_client("retired-node", area="study", suspended=True)
    hello = call_context(retired, EntryPoint.NODE_HELLO)

    for _ in range(1000):
        refusal = guard.admit(hello)
        assert refusal is not None
        await guard.conclude(hello, refusal, clock.monotonic())

    assert [(r.reason, r.count) for r in sink.records] == [(ReasonCode.CLIENT_SUSPENDED, 1)]
    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.REFUSED) == 1000

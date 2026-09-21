"""No audit flood: silent polls, and one record a minute, with a count, for a free refusal.

The minute is written as the literal 60 of docs/CONTRACTS.md, never computed from the module's
own constant: a test that scales with the figure cannot notice it change.
"""

from __future__ import annotations

import pytest

from haso_house.domain.audit import AuditRecord
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import call_context
from haso_house.testing.elm_cottage import kitchen_node, lounge_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_guard import OpenLimiter
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.usecases.admission import COALESCE_WINDOW_S, COALESCED_REASONS, Admission

ACT = call_context(kitchen_node(), EntryPoint.ACT, request_id="act")
LIMITED = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})
POLLS = [EntryPoint.NODE_HELLO, EntryPoint.RESOURCE_OUTBOX]


@pytest.fixture
def sink() -> InMemoryAuditSink:
    return InMemoryAuditSink()


@pytest.fixture
def guard(clock: FakeClock, telemetry: RecordingTelemetry, sink: InMemoryAuditSink) -> Admission:
    return Admission(OpenLimiter(), sink, clock, telemetry)


def limited(records: list[AuditRecord]) -> list[AuditRecord]:
    return [record for record in records if record.reason is ReasonCode.RATE_LIMITED]


async def refuse(guard: Admission, ctx: CallContext, times: int) -> None:
    for _ in range(times):
        await guard.conclude(ctx, LIMITED, 0.0)


def test_the_refusals_admission_gives_are_the_coalesced_ones_a_minute_at_a_time() -> None:
    assert COALESCE_WINDOW_S == 60.0
    assert {
        ReasonCode.RATE_LIMITED,
        ReasonCode.CLIENT_SUSPENDED,
        ReasonCode.SCOPE_MISSING,
    } == COALESCED_REASONS


@pytest.mark.parametrize("poll", POLLS, ids=lambda poll: poll.value)
async def test_a_successful_thirty_second_poll_writes_no_record_but_is_still_counted(
    guard: Admission, sink: InMemoryAuditSink, telemetry: RecordingTelemetry, poll: EntryPoint
) -> None:
    ctx = call_context(kitchen_node(), poll)

    for _ in range(120):  # an hour of heartbeats
        await guard.conclude(ctx, ToolEnvelope.ok(), 0.0)

    assert sink.records == []
    assert telemetry.total(MetricName.TOOL_CALLS, tool=poll, status=EnvelopeStatus.OK) == 120


@pytest.mark.parametrize("poll", POLLS, ids=lambda poll: poll.value)
@pytest.mark.parametrize(
    "reason",
    [ReasonCode.CLIENT_SUSPENDED, ReasonCode.CONTRACT_UNSUPPORTED, ReasonCode.HOUSE_UNAVAILABLE],
    ids=lambda reason: reason.value,
)
async def test_a_poll_that_is_not_answered_ok_is_always_recorded(
    guard: Admission, sink: InMemoryAuditSink, poll: EntryPoint, reason: ReasonCode
) -> None:
    await guard.conclude(call_context(kitchen_node(), poll), ToolEnvelope.because(reason), 0.0)

    (record,) = sink.records
    assert (record.tool, record.reason) == (poll, reason)


async def test_an_ordinary_tool_is_recorded_when_it_succeeds(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    await guard.conclude(call_context(kitchen_node(), EntryPoint.OUTBOX_ACK), ToolEnvelope.ok(), 0)

    assert [record.tool for record in sink.records] == [EntryPoint.OUTBOX_ACK]
    assert sink.records[0].count is None, "count is for coalesced records only"


async def test_the_first_rate_limited_refusal_is_recorded_at_once_and_the_rest_are_tallied(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    await refuse(guard, ACT, 1)
    assert [record.count for record in sink.records] == [1], "the trail shows it when it happens"

    for _ in range(9):
        await clock.advance(5)
        await refuse(guard, ACT, 1)

    assert [record.count for record in sink.records] == [1], "one record a minute"
    rate_limited = {"tool": EntryPoint.ACT, "reason": ReasonCode.RATE_LIMITED}
    assert telemetry.total(MetricName.TOOL_REFUSALS, **rate_limited) == 10, "metrics see each one"
    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.REFUSED) == 10


async def test_the_next_refusal_after_the_minute_carries_the_count_of_those_it_stands_for(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock
) -> None:
    await refuse(guard, ACT, 10)
    await clock.advance(60)

    await refuse(guard, call_context(kitchen_node(), EntryPoint.ACT, request_id="later"), 1)

    first, second = sink.records
    # Eleven refusals, each in exactly one record's count: the first, then nine tallied and this.
    assert (first.count, second.count) == (1, 10)
    assert second.request_id == "later"
    assert second.at == clock.now()


async def test_a_closed_window_is_written_out_by_whatever_call_is_concluded_next(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock
) -> None:
    await refuse(guard, ACT, 4)
    await clock.advance(30)
    last_refused_at = clock.now()
    await refuse(guard, call_context(kitchen_node(), EntryPoint.ACT, request_id="last"), 1)
    await clock.advance(29)

    await guard.conclude(call_context(lounge_node(), EntryPoint.FIND), ToolEnvelope.ok(), 0.0)
    assert len(sink.records) == 2, "the minute is not over: only the lounge's own record"

    await clock.advance(1)
    await guard.conclude(call_context(lounge_node(), EntryPoint.FIND), ToolEnvelope.ok(), 0.0)

    # The call's own record comes first: with a slow disk it is the one to get through.
    assert sink.records[2].client_id == lounge_node().client_id
    tally = sink.records[3]
    assert (tally.client_id, tally.reason, tally.count) == (
        kitchen_node().client_id,
        ReasonCode.RATE_LIMITED,
        4,
    )
    assert (tally.request_id, tally.at) == ("last", last_refused_at), "the latest it stands for"

    await guard.conclude(call_context(lounge_node(), EntryPoint.FIND), ToolEnvelope.ok(), 0.0)
    assert len(limited(sink.records)) == 2, "a tally is written once"


async def test_a_written_tally_opens_a_new_minute(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock
) -> None:
    await refuse(guard, ACT, 3)
    await clock.advance(60)
    await guard.conclude(call_context(lounge_node(), EntryPoint.FIND), ToolEnvelope.ok(), 0.0)
    assert [record.count for record in limited(sink.records)] == [1, 2]

    await clock.advance(1)
    await refuse(guard, ACT, 5)

    assert [record.count for record in limited(sink.records)] == [1, 2], "still one a minute"
    await clock.advance(60)
    await refuse(guard, ACT, 1)
    assert [record.count for record in limited(sink.records)] == [1, 2, 6]


async def test_refusals_are_coalesced_per_client_per_bucket_and_per_reason(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    unscoped = ToolEnvelope.because(ReasonCode.SCOPE_MISSING)
    await refuse(guard, ACT, 5)
    await refuse(guard, call_context(kitchen_node(), EntryPoint.RUN_ROUTINE), 5)  # same bucket
    await refuse(guard, call_context(kitchen_node(), EntryPoint.FIND), 5)  # another bucket
    await refuse(guard, call_context(lounge_node(), EntryPoint.ACT), 5)  # another client
    for _ in range(5):  # another reason
        await guard.conclude(ACT, unscoped, 0.0)

    recorded = [(r.client_id, r.tool, r.reason, r.count) for r in sink.records]
    assert recorded == [
        (kitchen_node().client_id, EntryPoint.ACT, ReasonCode.RATE_LIMITED, 1),
        (kitchen_node().client_id, EntryPoint.FIND, ReasonCode.RATE_LIMITED, 1),
        (lounge_node().client_id, EntryPoint.ACT, ReasonCode.RATE_LIMITED, 1),
        (kitchen_node().client_id, EntryPoint.ACT, ReasonCode.SCOPE_MISSING, 1),
    ]


async def test_a_rate_limited_poll_is_recorded_and_coalesced_like_any_other_call(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    await refuse(guard, call_context(kitchen_node(), EntryPoint.NODE_HELLO), 20)

    assert [(record.tool, record.count) for record in sink.records] == [(EntryPoint.NODE_HELLO, 1)]


async def test_a_refusal_that_cost_a_token_is_never_coalesced(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    # The rate limit bounds these, and each one may have to be explained on its own later.
    for _ in range(3):
        await guard.conclude(ACT, ToolEnvelope.because(ReasonCode.NEVER_TIER), 0.0)

    assert [record.count for record in sink.records] == [None, None, None]


async def test_a_minute_that_closes_with_nothing_tallied_writes_nothing(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock
) -> None:
    await refuse(guard, ACT, 1)
    await clock.advance(60)

    await guard.conclude(call_context(lounge_node(), EntryPoint.NODE_HELLO), ToolEnvelope.ok(), 0.0)
    assert [r.count for r in sink.records] == [1], "the one refusal is on record: nothing is due"

    await refuse(guard, ACT, 1)
    assert [r.count for r in sink.records] == [1, 1], "and the next one is on record at once"

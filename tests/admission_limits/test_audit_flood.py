"""NO AUDIT FLOOD: polls that succeed write nothing, and free refusals become one record a minute.

The second half runs the guard over the REAL token buckets, to show a looping client end to end,
and the last test runs the real server, to show what a restart leaves of a flood.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ENTRY_POINTS,
    AuditKind,
    AuditRecord,
    CallContext,
    Client,
    ClientLimits,
    EntryPoint,
    EnvelopeStatus,
    ReasonCode,
    Scope,
    ToolEnvelope,
)
from haso_house.ports import MetricName
from haso_house.ratelimit import TokenBucketLimiter
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    FakeClock,
    InMemoryAuditSink,
    RecordingTelemetry,
    call_context,
    client_entry,
    kitchen_node,
    lounge_node,
    voice_client,
)
from haso_house.usecases import Admission
from tests.e2e.harness import edited_clients, open_cottage

ACT = call_context(kitchen_node(), EntryPoint.ACT, request_id="act")
LIMITED = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})
POLLS = [EntryPoint.NODE_HELLO, EntryPoint.RESOURCE_OUTBOX]


def limited(records: list[AuditRecord]) -> list[AuditRecord]:
    return [record for record in records if record.reason is ReasonCode.RATE_LIMITED]


async def refuse(guard: Admission, ctx: CallContext, times: int) -> None:
    for _ in range(times):
        await guard.conclude(ctx, LIMITED, 0.0)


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


@pytest.fixture
def buckets(clock: FakeClock, telemetry: RecordingTelemetry) -> TokenBucketLimiter:
    return TokenBucketLimiter(clock, telemetry)


@pytest.fixture
def metered(
    buckets: TokenBucketLimiter,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    sink: InMemoryAuditSink,
) -> Admission:
    return Admission(buckets, sink, clock, telemetry)


async def test_forty_calls_in_a_minute_leave_one_rate_limited_record_with_a_count(
    metered: Admission,
    sink: InMemoryAuditSink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
) -> None:
    for _ in range(40):
        refusal = metered.admit(ACT)
        await metered.conclude(ACT, refusal or ToolEnvelope.ok(), clock.monotonic())

    assert len(sink.records) == 31
    assert [record.count for record in limited(sink.records)] == [1]

    await clock.advance(60)
    assert metered.admit(ACT) is None, "a minute later the bucket is full again"
    await metered.conclude(ACT, ToolEnvelope.ok(), clock.monotonic())

    assert [record.count for record in limited(sink.records)] == [1, 9]
    assert telemetry.total(MetricName.RATE_LIMITED) == 10
    assert telemetry.total(MetricName.TOOL_CALLS) == 41


FREE_REFUSALS: dict[str, tuple[Client, EntryPoint, ReasonCode, int]] = {
    # who loops, over what, how each call is refused, and the per-minute figure of that bucket
    "a key without the scope reads house://persona": (
        replace(kitchen_node(), scopes=frozenset({Scope.HOUSE_ACT, Scope.NODE_SELF})),
        EntryPoint.RESOURCE_CONTEXT,
        ReasonCode.SCOPE_MISSING,
        60,
    ),
    "a suspended node says hello": (
        voice_client("retired-node", area="study", suspended=True),
        EntryPoint.NODE_HELLO,
        ReasonCode.CLIENT_SUSPENDED,
        12,
    ),
}


@pytest.mark.parametrize("case", FREE_REFUSALS)
async def test_a_client_refused_at_the_door_cannot_flood_the_trail_and_pays_nothing(
    case: str,
    metered: Admission,
    buckets: TokenBucketLimiter,
    sink: InMemoryAuditSink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
) -> None:
    client, tool, reason, per_minute = FREE_REFUSALS[case]
    looping = call_context(client, tool, request_id="loop")

    for _ in range(1000):  # refused, and free
        refusal = metered.admit(looping)
        assert refusal is not None
        assert refusal.reason is reason
        await metered.conclude(looping, refusal, clock.monotonic())

    assert [(r.reason, r.count) for r in sink.records] == [(reason, 1)]
    assert telemetry.total(MetricName.TOOL_REFUSALS, tool=tool, reason=reason) == 1000
    assert telemetry.total(MetricName.RATE_LIMITED) == 0
    for _ in range(per_minute):  # not one of the thousand cost a token: the bucket is still full
        assert buckets.try_acquire(client, ENTRY_POINTS[tool].bucket) == 0.0

    await clock.advance(60)
    await metered.conclude(call_context(lounge_node(), EntryPoint.FIND), ToolEnvelope.ok(), 0.0)

    flood = [r for r in sink.records if r.reason is reason]
    assert [r.count for r in flood] == [1, 999], "every refusal is in exactly one record's count"
    assert flood[1].request_id == "loop"


async def test_a_restart_in_the_middle_of_a_flood_leaves_its_size_on_the_trail() -> None:
    # The owner's answer to a key that hammers the server is an edit and a restart. The trail
    # "may count twice but never loses a count": the restart must not be the exception.
    hammering = replace(kitchen_node(), limits=ClientLimits(read_per_minute=3))
    clients = edited_clients("kitchen-node", client_entry(hammering, KITCHEN_NODE_KEY))

    async with open_cottage(clients=clients) as cottage:
        answers = [await cottage.call(KITCHEN_NODE_KEY, "find", {}) for _ in range(12)]
        assert [answer.outcome for answer in answers[3:]] == [("refused", "rate_limited")] * 9

    on_record = cottage.records(AuditKind.TOOL_CALL, ReasonCode.RATE_LIMITED)
    assert sum(record.count or 1 for record in on_record) == 9

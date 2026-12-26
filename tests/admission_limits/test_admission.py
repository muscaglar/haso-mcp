"""`Admission`, the one call guard: who is admitted at what cost, and how a call is accounted for.

`admit` and `charge` come first (suspension, kind, scope, rate, in that order); `conclude` follows
(the TOOL_CALL record, the log line, the metrics; what a person said goes nowhere else).
"""

from __future__ import annotations

import hashlib

import pytest

from haso_house.domain import (
    CONTRACT_VERSION,
    ENTRY_POINTS,
    AuditKind,
    AuditRecord,
    Client,
    ClientId,
    ClientKind,
    EntryPoint,
    EnvelopeStatus,
    RateBucket,
    ReasonCode,
    RequestId,
    Scope,
    SessionId,
    ToolEnvelope,
    TurnClaims,
)
from haso_house.ports import LogEvent, LogLevel, MetricName
from haso_house.ratelimit import TokenBucketLimiter
from haso_house.testing import (
    FakeClock,
    InMemoryAuditSink,
    OpenLimiter,
    RecordingTelemetry,
    call_context,
    clean_claims,
    kitchen_node,
    operator_client,
    voice_client,
)
from haso_house.usecases import Admission


def reason_of(answer: ToolEnvelope | None) -> ReasonCode | None:
    assert answer is not None, "the call should have been refused"
    assert answer.status is EnvelopeStatus.REFUSED
    return answer.reason


def test_a_suspended_client_is_refused_everything_and_pays_nothing(
    guard: Admission, limiter: OpenLimiter
) -> None:
    suspended = voice_client("retired-node", area="study", suspended=True)

    told = {tool.value: guard.admit(call_context(suspended, tool)) for tool in EntryPoint}

    # Suspension comes FIRST: also where the kind or the scope would have refused it anyway (an
    # operator's tool, a resource). EVERY entry point in one comparison, so that none can be given
    # a way round a revoked key, and a failure names each one that was.
    assert told == dict.fromkeys(told, ToolEnvelope.because(ReasonCode.CLIENT_SUSPENDED))
    assert limiter.acquired == []


@pytest.mark.parametrize(
    ("client", "tool"),
    [
        (kitchen_node(), EntryPoint.REGISTRY_LIST),
        (operator_client(), EntryPoint.ACT),
        (operator_client(), EntryPoint.RESOURCE_OUTBOX),
    ],
    ids=lambda value: value.value if isinstance(value, EntryPoint) else value.kind.value,
)
def test_a_client_of_a_kind_the_mount_does_not_serve_is_refused_and_pays_nothing(
    guard: Admission, limiter: OpenLimiter, client: Client, tool: EntryPoint
) -> None:
    assert reason_of(guard.admit(call_context(client, tool))) is ReasonCode.SCOPE_MISSING
    assert limiter.acquired == []


def test_the_kind_is_checked_on_its_own_not_only_through_the_scope(
    guard: Admission, limiter: OpenLimiter
) -> None:
    # The domain refuses to BUILD a voice client that holds operator:read, so one is forged here.
    # The guard's kind check must hold even if that validation is ever loosened.
    forged = operator_client("forged-node")
    object.__setattr__(forged, "kind", ClientKind.VOICE)
    assert forged.has_scope(Scope.OPERATOR_READ)

    answer = guard.admit(call_context(forged, EntryPoint.AUDIT_TAIL))

    assert reason_of(answer) is ReasonCode.SCOPE_MISSING
    assert limiter.acquired == []


@pytest.mark.parametrize(
    ("missing", "tool"),
    [
        (Scope.HOUSE_ACT, EntryPoint.ACT),
        (Scope.HOUSE_READ, EntryPoint.RESOURCE_CONTEXT),
        (Scope.NODE_SELF, EntryPoint.NODE_HELLO),
    ],
    ids=lambda value: value.value,
)
def test_a_key_without_the_scope_is_refused_and_pays_nothing(
    guard: Admission, limiter: OpenLimiter, missing: Scope, tool: EntryPoint
) -> None:
    node = kitchen_node()
    narrowed = Client(node.client_id, node.kind, node.scopes - {missing}, area=node.area)

    assert reason_of(guard.admit(call_context(narrowed, tool))) is ReasonCode.SCOPE_MISSING
    assert limiter.acquired == []


def test_a_key_without_the_scope_keeps_its_other_tools(guard: Admission) -> None:
    node = kitchen_node()
    read_only = Client(node.client_id, node.kind, frozenset({Scope.HOUSE_READ}), area=node.area)

    assert guard.admit(call_context(read_only, EntryPoint.QUERY)) is None


def test_every_entry_point_is_admitted_through_the_same_table(
    guard: Admission, limiter: OpenLimiter
) -> None:
    # Tools and the two resources: one table, one bucket each. EVERY entry point in one run, so
    # that none can be let in for nothing: each takes exactly one token, from its own bucket.
    served = (kitchen_node(), operator_client())
    turned_away: list[str] = []
    charged: list[tuple[ClientId, RateBucket]] = []

    for tool in EntryPoint:
        spec = ENTRY_POINTS[tool]
        (rightful,) = [client for client in served if client.has_scope(spec.scope)]
        if guard.admit(call_context(rightful, tool)) is not None:
            turned_away.append(tool.value)
        charged.append((rightful.client_id, spec.bucket))

    assert turned_away == []
    assert limiter.acquired == charged


@pytest.mark.parametrize("entry", ["admit", "charge"])
def test_an_empty_bucket_is_answered_rate_limited_with_the_retry_after(
    guard: Admission, limiter: OpenLimiter, entry: str
) -> None:
    limiter.empty.add(RateBucket.HOUSE_READ)
    limiter.retry_after_s = 1.5
    ask = guard.admit if entry == "admit" else guard.charge

    answer = ask(call_context(kitchen_node(), EntryPoint.FIND))

    assert reason_of(answer) is ReasonCode.RATE_LIMITED
    assert answer is not None
    assert answer.detail == {"retry_after_s": 1.5}
    assert answer.say, "a voice client is told to slow down"
    assert ask(call_context(kitchen_node(), EntryPoint.ACT)) is None, "another bucket"


def test_the_retry_of_a_pending_challenge_is_admitted_without_taking_a_token(
    guard: Admission, limiter: OpenLimiter
) -> None:
    limiter.empty.add(RateBucket.HOUSE_ACT)

    assert guard.admit(call_context(kitchen_node(), EntryPoint.ACT), charge=False) is None

    assert limiter.acquired == []


def test_an_uncharged_admission_still_checks_suspension_kind_and_scope(guard: Admission) -> None:
    suspended = voice_client("retired-node", suspended=True)

    uncharged = [
        guard.admit(call_context(suspended, EntryPoint.ACT), charge=False),
        guard.admit(call_context(operator_client(), EntryPoint.ACT), charge=False),
    ]

    assert [reason_of(answer) for answer in uncharged] == [
        ReasonCode.CLIENT_SUSPENDED,
        ReasonCode.SCOPE_MISSING,
    ]


def test_charge_takes_the_token_the_uncharged_admission_skipped(
    guard: Admission, limiter: OpenLimiter
) -> None:
    ctx = call_context(kitchen_node(), EntryPoint.RUN_ROUTINE)
    guard.admit(ctx, charge=False)

    assert guard.charge(ctx) is None

    assert limiter.acquired == [(kitchen_node().client_id, RateBucket.HOUSE_ACT)]


async def test_a_stale_confirmation_state_is_no_way_around_the_real_limiter() -> None:
    clock = FakeClock()
    guard = Admission(
        TokenBucketLimiter(clock, RecordingTelemetry()),
        InMemoryAuditSink(),
        clock,
        RecordingTelemetry(),
    )
    ctx = call_context(kitchen_node(), EntryPoint.ACT)

    # Forty supposed retries, each let off at first and charged once the ledger refused its id.
    answers = [guard.admit(ctx, charge=False) or guard.charge(ctx) for _ in range(40)]

    assert answers[:30] == [None] * 30
    assert [reason_of(answer) for answer in answers[30:]] == [ReasonCode.RATE_LIMITED] * 10
    assert guard.admit(ctx, charge=False) is None, "a REAL retry stays free while the bucket is dry"
    await clock.advance(2)
    assert guard.admit(ctx) is None, "and two seconds refill one act token"


SPOKEN = "turn on the kitchen ceiling light"
ACT = call_context(kitchen_node(), EntryPoint.ACT)


async def test_conclude_writes_one_tool_call_record_that_says_who_asked_for_what(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock
) -> None:
    await clock.advance(5)
    ctx = call_context(
        kitchen_node(), EntryPoint.RUN_ROUTINE, claims=clean_claims("s-7"), request_id="r-41"
    )

    began = clock.monotonic() - 0.25
    await guard.conclude(
        ctx, ToolEnvelope.because(ReasonCode.UNKNOWN_ROUTINE), began, tainted=False
    )

    assert sink.records == [
        AuditRecord(
            at=clock.now(),
            kind=AuditKind.TOOL_CALL,
            request_id=RequestId("r-41"),
            client_id=kitchen_node().client_id,
            client_kind=ClientKind.VOICE,
            session_id=SessionId("s-7"),
            tool=EntryPoint.RUN_ROUTINE,
            status=EnvelopeStatus.REFUSED,
            reason=ReasonCode.UNKNOWN_ROUTINE,
            duration_ms=250,
            tainted=False,
            wake_word=True,
        )
    ]


async def test_the_record_carries_the_tainted_it_was_given_not_the_clients_claim(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    claims_clean = call_context(kitchen_node(), EntryPoint.ACT, claims=clean_claims())
    claims_tainted = call_context(
        kitchen_node(),
        EntryPoint.ACT,
        claims=TurnClaims(SessionId("s-1"), False, True, (), ""),
    )

    await guard.conclude(claims_clean, ToolEnvelope.ok(), 0.0, tainted=True)
    await guard.conclude(claims_tainted, ToolEnvelope.ok(), 0.0, tainted=False)
    await guard.conclude(claims_tainted, ToolEnvelope.ok(), 0.0)

    # The SERVER's view, as the taint ledger answered it; None when the use case never asked.
    assert [record.tainted for record in sink.records] == [True, False, None]
    assert [record.wake_word for record in sink.records] == [True, False, False]


async def test_a_call_without_usable_claims_is_recorded_with_no_session_and_no_wake_word(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    ctx = call_context(operator_client(), EntryPoint.AUDIT_TAIL, claims=TurnClaims.untrusted())

    await guard.conclude(ctx, ToolEnvelope.ok(), 0.0)

    (record,) = sink.records
    assert (record.session_id, record.wake_word, record.tainted) == (None, False, None)
    assert record.client_kind is ClientKind.OPERATOR


@pytest.mark.parametrize(
    ("answer", "stored"),
    [
        (ToolEnvelope.ok(), SPOKEN),
        (ToolEnvelope.because(ReasonCode.TAINTED_SESSION), SPOKEN),
        (ToolEnvelope.silent(ReasonCode.NO_MATCH), None),
        (ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED), None),
    ],
    ids=["ok", "refused", "no-match", "house-away"],
)
async def test_what_a_person_said_is_kept_only_when_the_house_handled_or_refused_it(
    guard: Admission, sink: InMemoryAuditSink, answer: ToolEnvelope, stored: str | None
) -> None:
    ctx = call_context(kitchen_node(), EntryPoint.HANDLE_UTTERANCE)

    await guard.conclude(ctx, answer, 0.0, tainted=False, text=SPOKEN)

    (record,) = sink.records
    assert record.text == stored
    assert record.text_digest == hashlib.sha256(SPOKEN.encode()).hexdigest()


@pytest.mark.parametrize(
    ("tool", "stored"),
    [
        (EntryPoint.NOTES_APPEND, SPOKEN),
        (EntryPoint.TODO_ADD, SPOKEN),
        (EntryPoint.RUN_ROUTINE, None),
    ],
)
async def test_the_words_of_a_note_that_could_not_be_saved_stay_and_those_of_a_sentence_do_not(
    guard: Admission, sink: InMemoryAuditSink, tool: EntryPoint, stored: str | None
) -> None:
    # The note stands nowhere else. A sentence, here one that names a routine, went on to a model.
    ctx = call_context(kitchen_node(), tool)

    await guard.conclude(ctx, ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE), 0.0, text=SPOKEN)

    (record,) = sink.records
    assert record.text == stored
    assert record.text_digest == hashlib.sha256(SPOKEN.encode()).hexdigest()


async def test_a_call_that_carries_no_words_records_neither_text_nor_digest(
    guard: Admission, sink: InMemoryAuditSink
) -> None:
    spoken_in_claims = call_context(
        kitchen_node(), EntryPoint.ACT, claims=clean_claims(transcript=SPOKEN)
    )

    await guard.conclude(spoken_in_claims, ToolEnvelope.ok(), 0.0)

    (record,) = sink.records
    assert (record.text, record.text_digest) == (None, None), "the transcript claim is not `text`"


async def test_what_a_person_said_never_reaches_a_log_field_or_a_label(
    guard: Admission, telemetry: RecordingTelemetry
) -> None:
    ctx = call_context(
        kitchen_node(), EntryPoint.HANDLE_UTTERANCE, claims=clean_claims(transcript=SPOKEN)
    )

    await guard.conclude(ctx, ToolEnvelope.because(ReasonCode.NEVER_TIER), 0.0, text=SPOKEN)

    emitted = repr(telemetry.events) + repr(telemetry.metrics) + repr(telemetry.spans)
    assert "kitchen ceiling" not in emitted
    assert hashlib.sha256(SPOKEN.encode()).hexdigest() not in emitted


async def test_every_call_is_logged_with_its_status_reason_duration_and_contract(
    guard: Admission, telemetry: RecordingTelemetry, clock: FakeClock
) -> None:
    started = clock.monotonic()
    await clock.advance(0.25)

    await guard.conclude(ACT, ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED), started)
    await guard.conclude(ACT, ToolEnvelope.ok(), clock.monotonic())

    unavailable, done = telemetry.events_named(LogEvent.TOOL_CALL_FINISHED)
    assert unavailable.level is LogLevel.INFO
    assert unavailable.fields == {
        "status": EnvelopeStatus.UNAVAILABLE,
        "reason": ReasonCode.HOUSE_NOT_SYNCED,
        "duration_ms": 250.0,
        "contract": CONTRACT_VERSION,
        "dry_run": False,
        "replayed": False,
    }
    assert (done.fields["status"], done.fields["reason"]) == (EnvelopeStatus.OK, None)
    assert done.fields["duration_ms"] == 0.0


async def test_an_answer_already_given_is_marked_on_its_record_and_its_log_line(
    guard: Admission, sink: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    # A replay leaves no DECISION and no EXECUTION record: this mark is all that tells a reader
    # of the trail why a call that answered `ok` changed nothing. It is read off the ANSWER.
    await guard.conclude(ACT, ToolEnvelope.ok(detail={"changed": [], "replayed": True}), 0.0)
    await guard.conclude(ACT, ToolEnvelope.ok(detail={"changed": [], "replayed": False}), 0.0)
    await guard.conclude(ACT, ToolEnvelope.ok(), 0.0)

    assert [record.replayed for record in sink.records] == [True, None, None]
    logged = telemetry.events_named(LogEvent.TOOL_CALL_FINISHED)
    assert [line.fields["replayed"] for line in logged] == [True, False, False]


async def test_a_dry_run_is_marked_on_its_record_and_its_log_line_whatever_the_answer(
    guard: Admission, sink: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    # A miss or a refusal at the door leaves no DECISION record: this is then the only mark that
    # tells a replayed call from a live one.
    await guard.conclude(ACT, ToolEnvelope.because(ReasonCode.NO_MATCH), 0.0, dry_run=True)
    await guard.conclude(ACT, ToolEnvelope.because(ReasonCode.NO_MATCH), 0.0)

    assert [record.dry_run for record in sink.records] == [True, None]
    logged = telemetry.events_named(LogEvent.TOOL_CALL_FINISHED)
    assert [event.fields["dry_run"] for event in logged] == [True, False]


@pytest.mark.parametrize(
    "reason",
    [
        ReasonCode.CONFIRMATION_DECLINED,
        ReasonCode.CHALLENGE_EXPIRED,
        ReasonCode.CHALLENGE_ROUNDS_EXCEEDED,
        ReasonCode.WITNESS_UNAVAILABLE,
    ],
)
async def test_a_question_is_counted_as_an_answer_and_a_no_without_its_reason(
    guard: Admission, telemetry: RecordingTelemetry, reason: ReasonCode
) -> None:
    question = ReasonCode.SOFT_CONFIRMATION_REQUIRED
    for asked in (question, reason):
        await guard.conclude(ACT, ToolEnvelope.because(asked), 0.0)

    lines = telemetry.events_named(LogEvent.TOOL_CALL_FINISHED)
    assert [line.fields["reason"] for line in lines] == [question, reason], "the log has it all"
    statuses = (EnvelopeStatus.OK, EnvelopeStatus.REFUSED)
    assert [telemetry.total(MetricName.TOOL_CALLS, status=status) for status in statuses] == [1, 1]
    assert telemetry.total(MetricName.TOOL_REFUSALS, tool=EntryPoint.ACT, reason=None) == 1
    assert telemetry.total(MetricName.TOOL_REFUSALS) == 1


async def test_every_call_is_counted_and_timed_and_only_refusals_count_as_refusals(
    guard: Admission, telemetry: RecordingTelemetry, clock: FakeClock
) -> None:
    await clock.advance(1.5)
    for answer in (
        ToolEnvelope.ok(),
        ToolEnvelope.because(ReasonCode.NEVER_TIER),
        ToolEnvelope.because(ReasonCode.NEVER_TIER),
        ToolEnvelope.because(ReasonCode.NO_MATCH),
        ToolEnvelope.because(ReasonCode.EXECUTION_FAILED),
    ):
        await guard.conclude(ACT, answer, 0.0)

    voice_act = {"tool": EntryPoint.ACT, "client_kind": ClientKind.VOICE}
    assert telemetry.total(MetricName.TOOL_CALLS) == 5
    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.OK, **voice_act) == 1
    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.REFUSED, **voice_act) == 2
    assert telemetry.total(MetricName.TOOL_CALLS, status=EnvelopeStatus.MISS, **voice_act) == 1
    assert telemetry.total(MetricName.TOOL_REFUSALS) == 2, "a miss or an outage is not a refusal"
    assert (
        telemetry.total(MetricName.TOOL_REFUSALS, tool=EntryPoint.ACT, reason=ReasonCode.NEVER_TIER)
        == 2
    )
    durations = [m.value for m in telemetry.metrics if m.metric is MetricName.TOOL_CALL_DURATION]
    assert durations == [1.5] * 5, "seconds, from the monotonic reading the use case took"

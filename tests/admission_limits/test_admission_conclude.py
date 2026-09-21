"""Accounting for a finished call: the TOOL_CALL record, the log line and the metrics."""

from __future__ import annotations

import hashlib

import pytest

from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.clients import ClientKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import CONTRACT_VERSION, EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import RequestId, SessionId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TurnClaims
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import call_context, clean_claims, operator_client
from haso_house.testing.elm_cottage import kitchen_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_guard import OpenLimiter
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.usecases.admission import Admission

SPOKEN = "turn on the kitchen ceiling light"
ACT = call_context(kitchen_node(), EntryPoint.ACT)


@pytest.fixture
def sink() -> InMemoryAuditSink:
    return InMemoryAuditSink()


@pytest.fixture
def guard(clock: FakeClock, telemetry: RecordingTelemetry, sink: InMemoryAuditSink) -> Admission:
    return Admission(OpenLimiter(), sink, clock, telemetry)


async def test_conclude_returns_the_very_envelope_it_was_given(guard: Admission) -> None:
    answer = ToolEnvelope.ok(detail={"changed": ["light.kitchen_ceiling"]})

    assert await guard.conclude(ACT, answer, 0.0) is answer


async def test_conclude_writes_one_tool_call_record_that_says_who_asked_for_what(
    guard: Admission, sink: InMemoryAuditSink, clock: FakeClock
) -> None:
    await clock.advance(5)
    ctx = call_context(
        kitchen_node(), EntryPoint.RUN_ROUTINE, claims=clean_claims("s-7"), request_id="r-41"
    )

    await guard.conclude(ctx, ToolEnvelope.because(ReasonCode.UNKNOWN_ROUTINE), 5.0, tainted=False)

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
        (ToolEnvelope.because(ReasonCode.SOME_CALLS_FAILED), SPOKEN),
        (ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED), None),
        (ToolEnvelope.silent(ReasonCode.NO_MATCH), None),
    ],
    ids=["ok", "refused", "partial", "not-recognised", "no-match"],
)
async def test_what_a_person_said_is_kept_unless_nothing_in_the_house_matched_it(
    guard: Admission, sink: InMemoryAuditSink, answer: ToolEnvelope, stored: str | None
) -> None:
    ctx = call_context(kitchen_node(), EntryPoint.HANDLE_UTTERANCE)

    await guard.conclude(ctx, answer, 0.0, tainted=False, text=SPOKEN)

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
    }
    assert (done.fields["status"], done.fields["reason"]) == (EnvelopeStatus.OK, None)
    assert done.fields["duration_ms"] == 0.0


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


async def test_a_start_reading_from_the_future_is_timed_as_zero(
    guard: Admission, telemetry: RecordingTelemetry
) -> None:
    await guard.conclude(ACT, ToolEnvelope.ok(), 99.0)

    assert telemetry.last(MetricName.TOOL_CALL_DURATION, tool=EntryPoint.ACT) == 0.0

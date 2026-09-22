"""What a run leaves behind: its EXECUTION record, a failed write of it, and its telemetry."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from datetime import timedelta

import pytest

from haso_house.domain import (
    ApprovalMinter,
    AuditKind,
    AuditRecord,
    CallService,
    CallStatus,
    ChallengeId,
    ClientId,
    ConfirmationProof,
    DecisionId,
    EntryPoint,
    EvidenceKind,
    HouseService,
    PolicyHash,
    ServiceCall,
    SoftConfirmation,
    Tier,
)
from haso_house.executor import Executor
from haso_house.ports import AuditSink, LogEvent, LogLevel, MetricName, SpanName
from haso_house.testing import (
    ELM_EPOCH,
    Elm,
    FakeClock,
    RecordingTelemetry,
    actuation_ref,
    approval_authority,
    approved_action,
)
from tests.executor.rig import (
    ATTIC,
    BUTTON_PRESS,
    KITCHEN_LIGHTS,
    TWELVE_LIGHTS,
    AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError,
    StubCaller,
    build_rig,
    lights_on,
    report_of,
    witnessed,
)

# ------------------------------------------------------------------------------------------------
# The EXECUTION record the executor writes itself: who changed what, under which decision.
# ------------------------------------------------------------------------------------------------

CEILING, COUNTER, _ = KITCHEN_LIGHTS
LIGHT_ON = HouseService.LIGHT_TURN_ON


async def test_an_execution_record_says_who_changed_what_under_which_decision() -> None:
    rig = build_rig()
    action = approved_action(
        rig.minter,
        lights_on(CEILING, ATTIC, COUNTER),
        request_id="request-41",
        decision_id="decision-17",
    )

    report = await rig.executor.execute(action)

    assert rig.audit.records == [
        AuditRecord(
            at=report.finished_at,
            kind=AuditKind.EXECUTION,
            request_id=action.ref.request_id,
            client_id=action.client_id,
            tool=EntryPoint.ACT,
            decision_id=action.decision_id,
            tier=Tier.KEY_ALONE,
            entity_ids=(CEILING, COUNTER),
            failed_ids=(ATTIC,),
            services=("light.turn_on",),
            policy_hash=action.policy_hash,
        )
    ]


@pytest.mark.parametrize(
    ("proof", "tier", "names"),
    [
        (BUTTON_PRESS, Tier.WITNESS, (EvidenceKind.ENTITY_EDGE, Elm.kitchen_button, None)),
        (
            SoftConfirmation(ChallengeId("challenge-7"), ELM_EPOCH),
            Tier.KEY_ALONE,
            (None, None, "challenge-7"),
        ),
    ],
    ids=["a witnessed action names the evidence", "a soft yes names the challenge"],
)
async def test_the_record_of_a_confirmed_action_names_what_confirmed_it(
    proof: ConfirmationProof, tier: Tier, names: tuple[object, object, object]
) -> None:
    rig = build_rig()

    await rig.executor.execute(
        approved_action(rig.minter, lights_on(CEILING), tier=tier, proof=proof)
    )

    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert record.tier is tier
    assert (record.evidence_kind, record.evidence_entity, record.challenge_id) == names


async def test_the_record_of_an_undo_names_the_decision_it_reversed() -> None:
    # "Who switched that off again, and what were they taking back?" is answered from the trail:
    # the EXECUTION record of the undo is the only one that links the two runs.
    rig = build_rig()
    await rig.executor.execute(
        approved_action(rig.minter, lights_on(CEILING), decision_id="decision-17")
    )
    undo = rig.minter.mint(
        decision_id=DecisionId("decision-18"),
        client_id=ClientId("kitchen-node"),
        tool=EntryPoint.UNDO,
        tier=Tier.KEY_ALONE,
        calls=(ServiceCall(HouseService.LIGHT_TURN_OFF, (CEILING,)),),
        ref=replace(actuation_ref("undo-1"), undo_of=DecisionId("decision-17")),
        policy_hash=PolicyHash("policy-hash-1"),
        approved_at=ELM_EPOCH,
        proof=None,
    )

    await rig.executor.execute(undo)

    acted, undone = rig.audit.of_kind(AuditKind.EXECUTION)
    assert (acted.decision_id, acted.undo_of) == ("decision-17", None)
    assert (undone.decision_id, undone.undo_of, undone.tool) == (
        "decision-18",
        "decision-17",
        EntryPoint.UNDO,
    )
    assert rig.state_of(CEILING) == "off"


async def test_the_record_is_stamped_when_the_last_call_ended() -> None:
    clock = FakeClock()
    rig = build_rig(StubCaller(clock, every_call_takes=2.0), clock=clock)
    running = await rig.running(approved_action(rig.minter, lights_on(CEILING)))

    await clock.advance(2)

    report = report_of(running)
    assert report.finished_at == ELM_EPOCH + timedelta(seconds=2)
    assert [record.at for record in rig.audit.records] == [report.finished_at]


# ------------------------------------------------------------------------------------------------
# When the EXECUTION record cannot be written, the report of what changed stands all the same.
# ------------------------------------------------------------------------------------------------


async def test_a_record_that_cannot_be_written_leaves_the_report_unchanged() -> None:
    rig, twin = build_rig(), build_rig()
    rig.audit.failing = True
    action = approved_action(rig.minter, lights_on(CEILING, ATTIC))

    report = await rig.executor.execute(action)

    expected = await twin.executor.execute(approved_action(twin.minter, lights_on(CEILING, ATTIC)))
    assert report == expected
    assert rig.state_of(CEILING) == "on"
    assert rig.audit.records == []
    assert len(rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)) == 1


async def test_a_failure_the_sink_reports_itself_is_not_reported_a_second_time() -> None:
    rig = build_rig()
    rig.audit.failing = True

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING)))

    assert rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED) == []
    assert rig.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 0


async def test_a_report_whose_record_failed_is_still_the_answer_to_a_retry() -> None:
    rig = build_rig()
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


async def test_the_worst_run_is_over_in_thirty_five_seconds(stalled: _StalledSink) -> None:
    """Twelve entities whose caller ignores its own limit, and a dead disk: 33 s, then 2 s."""
    desk = _Desk.over(stalled, every_call_takes=3600.0)
    running = asyncio.ensure_future(desk.executor.execute(witnessed(desk.minter, *TWELVE_LIGHTS)))

    await desk.clock.advance(34.9)
    still_running = not running.done()
    await desk.clock.advance(0.1)

    assert still_running
    report = report_of(running)
    assert report.failed_ids == TWELVE_LIGHTS
    assert (report.finished_at - report.started_at).total_seconds() == 33.0


@pytest.mark.parametrize(
    ("error", "logged_as"),
    [
        (RuntimeError("the writer thread is gone"), "RuntimeError"),
        # A class name is third-party data too: only a short token goes into a log field.
        (
            AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError(),
            "unknown_error",
        ),
    ],
    ids=["a short class name", "a class name no log field may hold"],
)
async def test_a_sink_error_the_port_does_not_declare_leaves_the_report_unchanged(
    error: Exception, logged_as: str
) -> None:
    desk = _Desk.over(_BrokenSink(error))
    twin = build_rig(StubCaller(desk.clock), clock=desk.clock)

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
    assert failed.fields == {"kind": AuditKind.EXECUTION, "error_type": logged_as}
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


# ------------------------------------------------------------------------------------------------
# What the executor logs, traces and counts, against the strict recording telemetry.
# ------------------------------------------------------------------------------------------------


async def test_a_finished_run_is_logged_with_counts_and_services_never_with_entities() -> None:
    rig = build_rig()
    calls = (
        *lights_on(CEILING, ATTIC),
        ServiceCall(HouseService.MEDIA_PAUSE, (Elm.kitchen_speaker,)),
    )

    await rig.executor.execute(approved_action(rig.minter, calls))

    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.level is LogLevel.INFO
    assert finished.fields == {
        "executed": 2,
        "failed": 1,
        "duration_ms": 0.0,
        "replayed": False,
        "services": ("light.turn_on", "media_player.media_pause"),
    }


async def test_every_call_is_a_span_under_the_run_and_a_counter_by_service_and_status() -> None:
    rig = build_rig()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC, COUNTER)))

    (run,) = rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    assert run.attributes == {"entity_count": 3, "executed": 2, "failed": 1, "replayed": False}
    assert run.finished
    calls = rig.telemetry.spans_named(SpanName.EXECUTOR_CALL)
    assert [span.attributes for span in calls] == [
        {"service": LIGHT_ON, "status": CallStatus.EXECUTED},
        {"service": LIGHT_ON, "status": CallStatus.FAILED},
        {"service": LIGHT_ON, "status": CallStatus.EXECUTED},
    ]
    assert all(span.parent is run and span.finished for span in calls)
    counted = rig.telemetry.total
    assert counted(MetricName.EXECUTOR_CALLS, service=LIGHT_ON, status=CallStatus.EXECUTED) == 2
    assert counted(MetricName.EXECUTOR_CALLS, service=LIGHT_ON, status=CallStatus.FAILED) == 1
    assert counted(MetricName.EXECUTOR_CALLS) == 3


async def test_a_call_that_did_not_succeed_is_a_warning_with_its_code() -> None:
    rig = build_rig()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC)))

    (failed,) = rig.telemetry.events_named(LogEvent.EXECUTOR_CALL_FAILED)
    assert failed.level is LogLevel.WARNING
    assert failed.fields == {
        "service": LIGHT_ON,
        "status": CallStatus.FAILED,
        "error_code": "not_found",
    }


async def test_a_clean_run_logs_nothing_above_info() -> None:
    rig = build_rig()

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING)))

    assert rig.telemetry.at_or_above(LogLevel.WARNING) == []


async def test_the_duration_of_a_run_is_observed_in_seconds() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    running = await rig.running(approved_action(rig.minter, lights_on(CEILING)))

    await rig.clock.advance(5)

    assert report_of(running).failed_ids == (CEILING,)
    assert rig.telemetry.last(MetricName.EXECUTOR_DURATION) == 5.0
    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.fields["duration_ms"] == 5000.0


async def test_a_replay_is_logged_traced_and_counted_as_one() -> None:
    rig = build_rig()
    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC)))

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING, ATTIC)))

    first, replay = rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    assert first.attributes["replayed"] is False
    assert replay.attributes == {"entity_count": 2, "executed": 1, "failed": 1, "replayed": True}
    assert [
        e.fields["replayed"] for e in rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    ] == [
        False,
        True,
    ]
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 1
    assert len(rig.telemetry.spans_named(SpanName.EXECUTOR_CALL)) == 2
    assert len([m for m in rig.telemetry.metrics if m.metric is MetricName.EXECUTOR_DURATION]) == 1


async def test_the_shielded_run_keeps_the_identifiers_its_caller_had_bound() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    with rig.telemetry.bound(request_id="request-1", decision_id="decision-1"):
        caller = await rig.running(approved_action(rig.minter, lights_on(CEILING)))
    caller.cancel()
    await rig.clock.settle()

    rig.link.release(CallService)
    await rig.executor.aclose()

    (finished,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FINISHED)
    assert finished.context == {"request_id": "request-1", "decision_id": "decision-1"}
    (call,) = rig.telemetry.spans_named(SpanName.EXECUTOR_CALL)
    assert call.context == finished.context

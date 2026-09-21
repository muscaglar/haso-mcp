"""What the executor refuses or answers from memory: a forged approval, and a repeated key."""

from __future__ import annotations

import gc
import weakref
from dataclasses import replace

import pytest

from haso_house.domain import AuditKind, CallService, ForgedApprovalError, InvalidValueError
from haso_house.executor import Executor
from haso_house.ports import (
    ActionRunner,
    IdempotencyConflictError,
    LogEvent,
    LogLevel,
    MetricName,
    SpanName,
)
from haso_house.testing import (
    Elm,
    FakeClock,
    InMemoryAuditSink,
    RecordingTelemetry,
    approval_authority,
    approved_action,
)
from tests.executor.rig import StubCaller, build_rig, lights_on, other_tasks, report_of

# ------------------------------------------------------------------------------------------------
# The executor runs nothing its seal does not cover. Goes red if the seal check is removed.
# ------------------------------------------------------------------------------------------------


def test_the_executor_is_an_action_runner() -> None:
    runner: ActionRunner = build_rig().executor

    assert isinstance(runner, Executor)


async def test_an_action_minted_under_another_seal_is_refused_and_nothing_happens() -> None:
    rig = build_rig()
    _, foreign_minter = approval_authority()
    forged = approved_action(foreign_minter, lights_on(Elm.kitchen_ceiling))

    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(forged)

    assert rig.link.asked == []
    assert rig.state_of(Elm.kitchen_ceiling) == "off"
    assert rig.audit.records == []
    assert rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE) == []


async def test_a_forged_approval_is_logged_at_error() -> None:
    rig = build_rig()
    _, foreign_minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(approved_action(foreign_minter, lights_on(Elm.kitchen_ceiling)))

    (logged,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FORGED_APPROVAL)
    assert logged.level is LogLevel.ERROR
    assert rig.telemetry.at_or_above(LogLevel.WARNING) == [logged]


async def test_a_forged_approval_does_not_use_up_the_idempotency_key_it_carried() -> None:
    rig = build_rig()
    _, foreign_minter = approval_authority()
    forged = approved_action(foreign_minter, lights_on(Elm.lounge_lamp), args_digest="forged")
    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(forged)

    report = await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))

    assert report.executed_ids == (Elm.kitchen_ceiling,)
    assert not report.replayed
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1


@pytest.mark.parametrize("digest", ["digest-1", "another-digest"])
async def test_a_forged_action_is_refused_before_its_key_is_even_looked_up(digest: str) -> None:
    """With a key the book knows, a forgery must be neither replayed nor called a conflict."""
    rig = build_rig()
    await rig.executor.execute(approved_action(rig.minter, lights_on(Elm.kitchen_ceiling)))
    _, foreign_minter = approval_authority()
    forged = approved_action(foreign_minter, lights_on(Elm.kitchen_ceiling), args_digest=digest)

    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(forged)

    assert len(rig.telemetry.events_named(LogEvent.EXECUTOR_FORGED_APPROVAL)) == 1
    assert rig.telemetry.events_named(LogEvent.EXECUTOR_IDEMPOTENCY_CONFLICT) == []
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0
    assert len(rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)) == 1
    assert len(rig.link.service_calls) == 1


async def test_a_forged_action_is_reported_as_forged_even_after_aclose() -> None:
    rig = build_rig()
    await rig.executor.aclose()
    _, foreign_minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(approved_action(foreign_minter, lights_on(Elm.kitchen_ceiling)))

    assert len(rig.telemetry.events_named(LogEvent.EXECUTOR_FORGED_APPROVAL)) == 1


@pytest.mark.parametrize(
    ("call_timeout_s", "replay_window_s", "max_concurrent"),
    [(0.0, 60.0, 4), (5.0, -1.0, 4), (5.0, 60.0, 0)],
)
def test_limits_under_which_a_run_could_never_finish_are_refused(
    call_timeout_s: float, replay_window_s: float, max_concurrent: int
) -> None:
    clock = FakeClock()
    seal, _ = approval_authority()

    with pytest.raises(InvalidValueError):
        Executor(
            StubCaller(clock),
            seal,
            InMemoryAuditSink(),
            clock,
            RecordingTelemetry(),
            call_timeout_s=call_timeout_s,
            replay_window_s=replay_window_s,
            max_concurrent=max_concurrent,
        )


# ------------------------------------------------------------------------------------------------
# The idempotency memory: same client, key and arguments are answered once for 60 seconds.
# ------------------------------------------------------------------------------------------------

CEILING_ON = lights_on(Elm.kitchen_ceiling)


async def test_the_same_client_key_and_digest_returns_the_stored_report_and_calls_nothing() -> None:
    rig = build_rig()
    first = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    await rig.clock.advance(59)

    retry = approved_action(rig.minter, CEILING_ON, decision_id="decision-2")
    again = await rig.executor.execute(retry)

    assert again == replace(first, replayed=True)
    assert not first.replayed
    assert len(rig.link.service_calls) == 1
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 1


async def test_after_sixty_seconds_the_same_request_runs_again() -> None:
    rig = build_rig()
    await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    await rig.clock.advance(60)

    again = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert not again.replayed
    assert len(rig.link.service_calls) == 2
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 2
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0


async def test_the_replay_window_is_the_one_the_executor_was_given() -> None:
    rig = build_rig(replay_window_s=10.0)
    await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    await rig.clock.advance(9)
    inside = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    await rig.clock.advance(1)
    outside = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert inside.replayed
    assert not outside.replayed
    assert len(rig.link.service_calls) == 2


async def test_the_window_is_measured_from_dispatch_not_from_the_end_of_the_run() -> None:
    clock = FakeClock()
    caller = StubCaller(clock, every_call_takes=4.0)
    rig = build_rig(caller, clock=clock)
    first = await rig.running(approved_action(rig.minter, CEILING_ON))
    await clock.advance(4)

    await clock.advance(55)
    at_59_s = await rig.running(approved_action(rig.minter, CEILING_ON))
    await clock.advance(1)
    at_60_s = await rig.running(approved_action(rig.minter, CEILING_ON))
    await clock.advance(4)

    assert not report_of(first).replayed
    assert report_of(at_59_s).replayed
    assert not report_of(at_60_s).replayed
    assert caller.started == [Elm.kitchen_ceiling, Elm.kitchen_ceiling]


async def test_the_same_key_with_other_arguments_is_a_conflict_and_calls_nothing() -> None:
    rig = build_rig()
    await rig.executor.execute(approved_action(rig.minter, CEILING_ON, args_digest="digest-1"))
    other = approved_action(rig.minter, lights_on(Elm.lounge_lamp), args_digest="digest-2")

    with pytest.raises(IdempotencyConflictError):
        await rig.executor.execute(other)

    assert rig.state_of(Elm.lounge_lamp) == "off"
    assert len(rig.link.service_calls) == 1
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1
    (logged,) = rig.telemetry.events_named(LogEvent.EXECUTOR_IDEMPOTENCY_CONFLICT)
    assert logged.level is LogLevel.WARNING


async def test_a_conflict_does_not_displace_the_stored_report() -> None:
    rig = build_rig()
    first = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    with pytest.raises(IdempotencyConflictError):
        await rig.executor.execute(approved_action(rig.minter, CEILING_ON, args_digest="other"))

    again = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert again == replace(first, replayed=True)


async def test_another_key_is_another_request() -> None:
    rig = build_rig()
    await rig.executor.execute(approved_action(rig.minter, CEILING_ON, idempotency_key="key-1"))

    again = await rig.executor.execute(
        approved_action(rig.minter, CEILING_ON, idempotency_key="key-2")
    )

    assert not again.replayed
    assert len(rig.link.service_calls) == 2


async def test_one_client_can_neither_replay_nor_block_another_clients_key() -> None:
    rig = build_rig()
    await rig.executor.execute(
        approved_action(rig.minter, CEILING_ON, client_id="kitchen-node", args_digest="digest-1")
    )

    report = await rig.executor.execute(
        approved_action(
            rig.minter,
            lights_on(Elm.lounge_lamp),
            client_id="lounge-node",
            args_digest="digest-2",
        )
    )

    assert not report.replayed
    assert report.executed_ids == (Elm.lounge_lamp,)
    assert rig.telemetry.events_named(LogEvent.EXECUTOR_IDEMPOTENCY_CONFLICT) == []


async def test_a_retry_while_the_first_run_is_still_going_joins_it() -> None:
    rig = build_rig()
    rig.link.hold(CallService)
    first = await rig.running(approved_action(rig.minter, CEILING_ON))
    second = await rig.running(approved_action(rig.minter, CEILING_ON, decision_id="decision-2"))

    rig.link.release(CallService)
    await rig.clock.settle()

    assert report_of(second) == replace(report_of(first), replayed=True)
    assert len(rig.link.service_calls) == 1
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1


async def test_a_run_still_going_is_not_forgotten_when_its_window_is_over() -> None:
    rig = build_rig(replay_window_s=1.0)
    rig.link.hold(CallService)
    first = await rig.running(approved_action(rig.minter, CEILING_ON))
    await rig.clock.advance(2)

    second = await rig.running(approved_action(rig.minter, CEILING_ON))
    rig.link.release(CallService)
    await rig.clock.settle()

    assert report_of(second).replayed
    assert not report_of(first).replayed
    assert len(rig.link.service_calls) == 1


async def test_a_finished_run_is_let_go_of_once_its_window_is_over() -> None:
    """Every call has a key of its own, so a run that were kept would be kept for ever."""
    rig = build_rig()
    rig.link.hold(CallService)
    await rig.running(approved_action(rig.minter, CEILING_ON))
    runs = [weakref.ref(task) for task in other_tasks() if "executor-run" in task.get_name()]
    rig.link.release(CallService)
    await rig.clock.advance(60)

    await rig.executor.execute(approved_action(rig.minter, CEILING_ON, idempotency_key="key-2"))
    gc.collect()

    assert len(runs) == 1
    assert runs[0]() is None


async def test_a_stored_failure_is_replayed_too() -> None:
    rig = build_rig()
    rig.link.disconnect()
    first = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    rig.link.reconnect()

    again = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert first.is_total_failure
    assert again == replace(first, replayed=True)
    assert rig.link.service_calls == ()

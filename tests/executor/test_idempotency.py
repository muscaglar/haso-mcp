"""The idempotency memory: same client, key and arguments are answered once for 60 seconds."""

from __future__ import annotations

import gc
import weakref
from dataclasses import replace

import pytest

from haso_house.domain.audit import AuditKind
from haso_house.domain.ha_requests import CallService
from haso_house.ports.actuation_path import IdempotencyConflictError
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import approved_action
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import FakeClock
from tests.executor.rig import StubCaller, bench, lights_on, other_tasks, report_of

CEILING_ON = lights_on(Elm.kitchen_ceiling)


async def test_the_same_client_key_and_digest_returns_the_stored_report_and_calls_nothing() -> None:
    rig = bench()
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
    rig = bench()
    await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    await rig.clock.advance(60)

    again = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert not again.replayed
    assert len(rig.link.service_calls) == 2
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 2
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0


async def test_the_replay_window_is_the_one_the_executor_was_given() -> None:
    rig = bench(replay_window_s=10.0)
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
    rig = bench(caller, clock=clock)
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
    rig = bench()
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
    rig = bench()
    first = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    with pytest.raises(IdempotencyConflictError):
        await rig.executor.execute(approved_action(rig.minter, CEILING_ON, args_digest="other"))

    again = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert again == replace(first, replayed=True)


async def test_another_key_is_another_request() -> None:
    rig = bench()
    await rig.executor.execute(approved_action(rig.minter, CEILING_ON, idempotency_key="key-1"))

    again = await rig.executor.execute(
        approved_action(rig.minter, CEILING_ON, idempotency_key="key-2")
    )

    assert not again.replayed
    assert len(rig.link.service_calls) == 2


async def test_one_client_can_neither_replay_nor_block_another_clients_key() -> None:
    rig = bench()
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
    rig = bench()
    rig.link.hold(CallService)
    first = await rig.running(approved_action(rig.minter, CEILING_ON))
    second = await rig.running(approved_action(rig.minter, CEILING_ON, decision_id="decision-2"))

    rig.link.release(CallService)
    await rig.clock.settle()

    assert report_of(second) == replace(report_of(first), replayed=True)
    assert len(rig.link.service_calls) == 1
    assert len(rig.audit.of_kind(AuditKind.EXECUTION)) == 1


async def test_a_run_still_going_is_not_forgotten_when_its_window_is_over() -> None:
    rig = bench(replay_window_s=1.0)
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
    rig = bench()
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
    rig = bench()
    rig.link.disconnect()
    first = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))
    rig.link.reconnect()

    again = await rig.executor.execute(approved_action(rig.minter, CEILING_ON))

    assert first.is_total_failure
    assert again == replace(first, replayed=True)
    assert rig.link.service_calls == ()

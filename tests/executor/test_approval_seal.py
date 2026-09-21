"""The executor runs nothing its seal does not cover. Goes red if the seal check is removed."""

from __future__ import annotations

import pytest

from haso_house.domain.audit import AuditKind
from haso_house.domain.errors import ForgedApprovalError, InvalidValueError
from haso_house.executor import Executor
from haso_house.ports.actuation_path import ActionRunner
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import approval_authority, approved_action
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.executor.rig import StubCaller, bench, lights_on


def test_the_executor_is_an_action_runner() -> None:
    runner: ActionRunner = bench().executor

    assert isinstance(runner, Executor)


async def test_an_action_minted_under_another_seal_is_refused_and_nothing_happens() -> None:
    rig = bench()
    _, foreign_minter = approval_authority()
    forged = approved_action(foreign_minter, lights_on(Elm.kitchen_ceiling))

    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(forged)

    assert rig.link.asked == []
    assert rig.state_of(Elm.kitchen_ceiling) == "off"
    assert rig.audit.records == []
    assert rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE) == []


async def test_a_forged_approval_is_logged_at_error() -> None:
    rig = bench()
    _, foreign_minter = approval_authority()

    with pytest.raises(ForgedApprovalError):
        await rig.executor.execute(approved_action(foreign_minter, lights_on(Elm.kitchen_ceiling)))

    (logged,) = rig.telemetry.events_named(LogEvent.EXECUTOR_FORGED_APPROVAL)
    assert logged.level is LogLevel.ERROR
    assert rig.telemetry.at_or_above(LogLevel.WARNING) == [logged]


async def test_a_forged_approval_does_not_use_up_the_idempotency_key_it_carried() -> None:
    rig = bench()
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
    rig = bench()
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
    rig = bench()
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

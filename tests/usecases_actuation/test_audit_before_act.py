"""FAIL CLOSED: a decision that cannot be put on the audit trail is a decision nobody acts on."""

from __future__ import annotations

import asyncio

from haso_house.domain.audit import AuditKind
from haso_house.domain.challenges import LONG_POLL_S, ConfirmationKind
from haso_house.domain.confirmation import SoftAnswer
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import Elm
from haso_house.usecases.actuation import AUDIT_WAIT_S
from tests.usecases_actuation.rig import (
    FIRST,
    Rig,
    answered,
    ctx,
    final,
    pending,
    retry_of,
    turn_on,
)

CLIENT_REQUEST_TIMEOUT_S = 30.0
"""What docs/CONTRACTS.md section 5 asks a client to allow for ONE retry of a confirmation."""

LONGEST_EXECUTION_S = 15.0
"""Twelve entities, four at a time, five seconds each: the bound `ActionRunner.execute` gives."""


async def test_when_the_decision_cannot_be_recorded_the_runner_is_never_called() -> None:
    # Move the audit write behind the execution and this test goes red: the light would be on.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.audit.failing = True

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.AUDIT_UNAVAILABLE,
    )
    assert rig.runner.executed == []
    assert rig.journal == [
        "admit",
        "observe",
        "snapshot",
        "resolve",
        "evaluate",
        "audit:decision",
        "conclude",
    ]


async def test_the_decision_is_on_the_trail_before_the_runner_is_asked() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)

    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)

    assert rig.journal.index("audit:decision") < rig.journal.index("execute")
    assert len(rig.records(AuditKind.DECISION)) == 1


async def test_without_a_decision_record_no_challenge_is_issued_either() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    rig.audit.failing = True

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.lounge_blind), FIRST))

    assert envelope.reason is ReasonCode.AUDIT_UNAVAILABLE
    assert rig.challenges.pending == {}
    assert "issue" not in rig.journal


async def test_a_trail_that_does_not_answer_counts_as_one_that_failed() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.audit.delay_s = 60.0

    call = asyncio.ensure_future(rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))
    await rig.clock.advance(AUDIT_WAIT_S)

    assert final(answered(call)).reason is ReasonCode.AUDIT_UNAVAILABLE
    assert rig.runner.executed == []
    assert rig.clock.sleepers == 0
    # A sink that hangs reports nothing itself, so the use case leaves the only trace there is.
    (failed,) = rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.fields == {"kind": AuditKind.DECISION, "error_type": "TimeoutError"}
    assert failed.context == {"decision_id": "decision-1"}
    assert rig.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == 1


async def test_a_slow_trail_costs_a_confirmed_retry_two_bounded_writes_and_no_more() -> None:
    # A confirmed retry is held for the long-poll, writes "consumed" and the second decision, and
    # then executes. A node that gives up first polls again and is told `challenge_unknown`
    # although the action ran, so everything this package waits for has to fit its timeout.
    rig = Rig()
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    light = turn_on(Elm.kitchen_ceiling)
    challenge = pending(await rig.control.act(ctx(), light, FIRST)).challenge
    rig.approves(Elm.kitchen_ceiling)
    rig.audit.delay_s = AUDIT_WAIT_S - 0.5
    before = rig.clock.monotonic()

    yes = retry_of(challenge, SoftAnswer.ACCEPTED)
    call = asyncio.ensure_future(rig.control.act(ctx(), light, yes))
    await rig.clock.advance(2 * rig.audit.delay_s)

    assert final(answered(call)).status is EnvelopeStatus.OK
    assert rig.clock.monotonic() - before == 2 * rig.audit.delay_s
    assert LONG_POLL_S + 2 * AUDIT_WAIT_S + LONGEST_EXECUTION_S < CLIENT_REQUEST_TIMEOUT_S


async def test_a_challenge_record_lost_to_a_hanging_trail_is_reported_too() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    light = turn_on(Elm.kitchen_ceiling)
    challenge = pending(await rig.control.act(ctx(), light, FIRST)).challenge
    rig.audit.delay_s = 60.0

    no = retry_of(challenge, SoftAnswer.DECLINED)
    call = asyncio.ensure_future(rig.control.act(ctx(), light, no))
    await rig.clock.advance(AUDIT_WAIT_S)

    # Written after the fact: the record is lost, its loss is reported, and the answer stands.
    assert final(answered(call)).reason is ReasonCode.CONFIRMATION_DECLINED
    (failed,) = rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.fields == {"kind": AuditKind.CHALLENGE, "error_type": "TimeoutError"}
    assert failed.context == {"challenge_id": "challenge-1"}


async def test_a_hang_up_is_not_concluded_and_leaves_nothing_waiting() -> None:
    # Cancellation is a normal outcome. A call the client abandoned has no TOOL_CALL record.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.audit.delay_s = 3.0

    call = asyncio.ensure_future(rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))
    await rig.clock.advance(1)
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)

    assert call.cancelled()
    assert rig.guard.concluded == []
    assert rig.runner.executed == []
    assert rig.clock.sleepers == 0

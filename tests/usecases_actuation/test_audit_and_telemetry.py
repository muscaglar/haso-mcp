"""What the path leaves behind, and in which order.

FAIL CLOSED: a decision that cannot be put on the audit trail is a decision nobody acts on.
Telemetry: `decision_id` and `challenge_id` are bound for what runs below, and nothing else.
The use cases report two things themselves: an audit write that HANGS (the sink cannot report
what it never finished), and what the undo memory made of a run (`undo.remembered`).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from haso_house.domain import (
    LONG_POLL_S,
    AuditKind,
    CallStatus,
    ConfirmationKind,
    DecisionId,
    EntityOutcome,
    EnvelopeStatus,
    ExecutionReport,
    HouseService,
    IdempotencyKey,
    ReasonCode,
    SoftAnswer,
    Tier,
)
from haso_house.ports import AUDIT_WRITE_LIMIT_S, LogEvent, MetricName, SpanName, UndoOutcome
from haso_house.testing import Elm, actuation_ref, kitchen_node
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
    await rig.clock.advance(2)  # literal seconds: the documented wait for one audit write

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
    rig.audit.delay_s = AUDIT_WRITE_LIMIT_S - 0.5
    before = rig.clock.monotonic()

    yes = retry_of(challenge, SoftAnswer.ACCEPTED)
    call = asyncio.ensure_future(rig.control.act(ctx(), light, yes))
    await rig.clock.advance(2 * rig.audit.delay_s)

    assert final(answered(call)).status is EnvelopeStatus.OK
    assert rig.clock.monotonic() - before == 2 * rig.audit.delay_s
    assert LONG_POLL_S + 2 * AUDIT_WRITE_LIMIT_S + LONGEST_EXECUTION_S < CLIENT_REQUEST_TIMEOUT_S


async def test_a_challenge_record_lost_to_a_hanging_trail_is_reported_too() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    light = turn_on(Elm.kitchen_ceiling)
    challenge = pending(await rig.control.act(ctx(), light, FIRST)).challenge
    rig.audit.delay_s = 60.0

    no = retry_of(challenge, SoftAnswer.DECLINED)
    call = asyncio.ensure_future(rig.control.act(ctx(), light, no))
    await rig.clock.advance(2)  # literal seconds: the documented wait for one audit write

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


async def test_a_hang_up_while_the_run_goes_on_leaves_nothing_to_undo() -> None:
    # The run outlives its caller, so the action remembered BEFORE it is no longer the last one:
    # an undo now would put back the wrong thing.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.approves(Elm.hallway_ceiling)
    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)
    undo_key, client_id = IdempotencyKey("undo-1"), kitchen_node().client_id
    assert rig.deps.undo.last(client_id, undo_key) is not None

    rig.runner.gate = asyncio.Event()
    call = asyncio.ensure_future(rig.control.act(ctx(), turn_on(Elm.hallway_ceiling), FIRST))
    await rig.clock.settle()
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)

    assert call.cancelled()
    assert len(rig.runner.executed) == 2  # the second run had begun
    assert rig.deps.undo.last(client_id, undo_key) is None
    # The log of the client says why a later `undo` finds nothing: a count, never an entity id.
    noted = [event.fields for event in rig.telemetry.events_named(LogEvent.UNDO_REMEMBERED)]
    assert noted == [
        {"outcome": UndoOutcome.REMEMBERED, "entity_count": 1},
        {"outcome": UndoOutcome.FORGOTTEN, "entity_count": 0},
    ]


async def test_a_run_in_which_every_call_failed_leaves_the_last_action_to_undo() -> None:
    # Home Assistant was briefly away: nothing ran, so the action before it is still the last.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.approves(Elm.hallway_ceiling)
    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)
    rig.runner.failing = {Elm.hallway_ceiling}

    failed = final(await rig.control.act(ctx(), turn_on(Elm.hallway_ceiling), FIRST))

    assert failed.reason is ReasonCode.EXECUTION_FAILED
    last = rig.deps.undo.last(kitchen_node().client_id, IdempotencyKey("undo-1"))
    assert last is not None
    assert last.entity_ids == (Elm.kitchen_ceiling,)


async def test_an_undo_marks_only_the_very_action_it_reversed() -> None:
    # An undo was still in the executor when the same client's NEXT action ended. The memory
    # holds that action now, and nobody has undone it.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)
    client_id, another_key = kitchen_node().client_id, IdempotencyKey("undo-2")
    held = rig.deps.undo.last(client_id, another_key)
    outcome = EntityOutcome(Elm.hallway_ceiling, HouseService.LIGHT_TURN_OFF, CallStatus.EXECUTED)
    late = ExecutionReport(DecisionId("the-undo"), (outcome,), rig.clock.now(), rig.clock.now())
    of_an_earlier_action = replace(actuation_ref("undo-1"), undo_of=DecisionId("long-gone"))

    rig.deps.undo.after_run(client_id, of_an_earlier_action, late, None, dispatched=0.0)

    assert held is not None
    assert rig.deps.undo.last(client_id, another_key) == held


BLIND = turn_on(Elm.lounge_blind)
LIGHT = turn_on(Elm.kitchen_ceiling)


async def test_the_decision_id_is_bound_around_the_evaluation_and_the_execution() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)

    await rig.control.act(ctx(), LIGHT, FIRST)

    (evaluated,) = rig.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (executed,) = rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    assert evaluated.context == {"decision_id": "decision-1"}
    assert executed.context == {"decision_id": "decision-1"}


async def test_the_decision_id_is_bound_around_the_decision_audit() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.audit.failing_kinds = {AuditKind.DECISION}

    await rig.control.act(ctx(), LIGHT, FIRST)

    (failed,) = rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.context == {"decision_id": "decision-1"}


async def test_the_challenge_id_is_bound_around_the_record_of_a_mint() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    rig.audit.failing_kinds = {AuditKind.CHALLENGE}

    await rig.control.act(ctx(), BLIND, FIRST)

    (failed,) = rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.context == {"decision_id": "decision-1", "challenge_id": "challenge-1"}


async def test_the_challenge_id_is_bound_around_every_retry_round() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    challenge = pending(await rig.control.act(ctx(), BLIND, FIRST)).challenge

    waiting = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(LONG_POLL_S)
    answered(waiting)
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )
    await rig.control.act(ctx(), BLIND, retry_of(challenge))

    waits = rig.telemetry.spans_named(SpanName.CHALLENGE_WAIT)
    assert [span.context for span in waits] == [{"challenge_id": "challenge-1"}] * 2
    confirmed = {"challenge_id": "challenge-1", "decision_id": "decision-2"}
    assert rig.telemetry.spans_named(SpanName.POLICY_EVALUATE)[1].context == confirmed
    assert rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)[0].context == confirmed


async def test_nothing_stays_bound_once_the_call_is_over() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)

    await rig.control.act(ctx(), LIGHT, FIRST)

    with rig.telemetry.span(SpanName.TOOL_CALL) as afterwards:
        pass
    assert afterwards.context == {}


async def test_the_path_reports_nothing_of_its_own_but_what_the_undo_memory_made_of_the_run() -> (
    None
):
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    challenge = pending(await rig.control.act(ctx(), BLIND, FIRST)).challenge
    await rig.clock.advance(1)  # evidence only counts when it is observed AFTER the mint
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )

    await rig.control.act(ctx(), BLIND, retry_of(challenge))

    (noted,) = rig.telemetry.events  # a cover "turned on" has no row in the undo table
    assert (noted.event, noted.fields["outcome"]) == (
        LogEvent.UNDO_REMEMBERED,
        UndoOutcome.NOT_UNDOABLE,
    )
    assert rig.telemetry.metrics == []
    # The three spans below are the doubles', opened where the real collaborators open theirs.
    assert [span.name for span in rig.telemetry.spans] == [
        SpanName.POLICY_EVALUATE,
        SpanName.CHALLENGE_WAIT,
        SpanName.POLICY_EVALUATE,
        SpanName.EXECUTOR_EXECUTE,
    ]

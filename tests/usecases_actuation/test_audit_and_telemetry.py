"""What the path leaves behind, and in which order.

FAIL CLOSED: a decision that cannot be put on the audit trail is a decision nobody acts on.
Telemetry: `decision_id` and `challenge_id` are bound for what runs below, and nothing else.
The use cases report two things themselves: an audit write that HANGS (the sink cannot report
what it never finished), and what the undo memory made of a run (`undo.remembered`).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from haso_house.domain import (
    LONG_POLL_S,
    AuditKind,
    CallService,
    CallStatus,
    ConfirmationKind,
    DecisionId,
    EntityOutcome,
    EntryPoint,
    EnvelopeStatus,
    ExecutionReport,
    HouseService,
    IdempotencyKey,
    ReasonCode,
    SoftAnswer,
    Tier,
)
from haso_house.executor import Executor
from haso_house.ha.facades import CALL_TIMEOUT_S
from haso_house.ports import AUDIT_WRITE_LIMIT_S, LogEvent, MetricName, SpanName, UndoOutcome
from haso_house.testing import (
    Elm,
    FakeHaLink,
    UncheckedHa,
    actuation_ref,
    approval_authority,
    elm_cottage,
    kitchen_node,
)
from haso_house.usecases import ControlService
from tests.executor.rig import TWELVE_LIGHTS
from tests.usecases_actuation.rig import (
    BLIND,
    FIRST,
    Rig,
    answered,
    confirm,
    ctx,
    final,
    pending,
    plan_of,
    retry_of,
    turn_on,
    utterance,
)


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


async def test_the_worst_confirmed_retry_takes_what_the_contract_tells_a_client_to_allow() -> None:
    # MEASURED on virtual time, with the executor and the limits the composition root wires:
    # held for the long-poll, the button pressed in its last second, twelve entities that never
    # answer, and a disk that takes almost its whole limit for every record. A node that gives
    # up earlier loses the final answer of an action that ran (docs/CONTRACTS.md section 5,
    # "Request timeout": 48 s with the TOOL_CALL record, which the call guard writes).
    seal, minter = approval_authority()
    rig = Rig(minter=minter)
    link = FakeHaLink(elm_cottage(rig.clock), rig.clock)
    link.hold(CallService)
    dead_house = UncheckedHa(link, timeout_s=CALL_TIMEOUT_S)
    executor = Executor(dead_house, seal, rig.audit, rig.clock, rig.telemetry)
    control = ControlService(replace(rig.deps, runner=executor), rig.lookup, routines=())
    lights = turn_on(*TWELVE_LIGHTS)
    rig.asks(ConfirmationKind.WITNESS, *TWELVE_LIGHTS)
    challenge = pending(await control.act(ctx(), lights, FIRST)).challenge
    rig.audit.delay_s = AUDIT_WRITE_LIMIT_S - 0.5
    ended: list[float] = []

    call = asyncio.ensure_future(control.act(ctx(), lights, retry_of(challenge)))
    call.add_done_callback(lambda _: ended.append(rig.clock.monotonic()))
    began = rig.clock.monotonic()
    await rig.clock.advance(LONG_POLL_S - 1)
    evidence = rig.press_the_button()
    rig.approves(*TWELVE_LIGHTS, tier=Tier.WITNESS, proof=evidence)
    await rig.clock.advance(60)

    assert final(answered(call)).reason is ReasonCode.EXECUTION_FAILED
    records, batches = 3, 3  # consumed, decision, execution; twelve entities, four at a time
    assert ended == [began + LONG_POLL_S + records * rig.audit.delay_s + batches * CALL_TIMEOUT_S]
    assert LONG_POLL_S + (records + 1) * AUDIT_WRITE_LIMIT_S + batches * CALL_TIMEOUT_S == 48.0
    await executor.aclose()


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
    hallway = turn_on(Elm.hallway_ceiling, key="turn-2-call-1")
    call = asyncio.ensure_future(rig.control.act(ctx(), hallway, FIRST))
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

    hallway = turn_on(Elm.hallway_ceiling, key="turn-2-call-1")
    failed = final(await rig.control.act(ctx(), hallway, FIRST))

    assert failed.reason is ReasonCode.EXECUTION_FAILED
    last = rig.deps.undo.last(kitchen_node().client_id, IdempotencyKey("undo-1"))
    assert last is not None
    assert last.entity_ids == (Elm.kitchen_ceiling,)


async def test_a_light_that_answered_too_late_is_put_back_with_the_others() -> None:
    # One hub answered and one did not. "Undone." with one of the two lights still on is untrue.
    rig = Rig()
    both = (Elm.kitchen_ceiling, Elm.hallway_ceiling)
    rig.approves(*both)
    rig.runner.late = {Elm.hallway_ceiling}

    partly = final(await rig.control.act(ctx(), turn_on(*both), FIRST))

    assert partly.reason is ReasonCode.SOME_CALLS_FAILED
    last = rig.deps.undo.last(kitchen_node().client_id, IdempotencyKey("undo-1"))
    assert last is not None
    assert last.entity_ids == both


async def test_a_run_cut_short_by_a_shutdown_leaves_nobody_waiting_and_nothing_to_undo() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.runner.gate = asyncio.Event()
    light = turn_on(Elm.kitchen_ceiling)
    call = asyncio.ensure_future(rig.control.act(ctx(), light, FIRST))
    await rig.clock.settle()
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)
    rig.runner.gate = None
    rig.approves(Elm.kitchen_ceiling)
    again = asyncio.ensure_future(rig.control.act(ctx(), light, FIRST))
    await rig.clock.settle()
    assert not again.done(), "the same call waits for its own run"

    ((_, tell),) = rig.runner.abandoned
    tell(None)  # the run left no report

    assert final(await asyncio.wait_for(again, 5.0)).status is EnvelopeStatus.OK
    assert len(rig.runner.executed) == 2, "nothing is known of the first, so it is decided afresh"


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


@pytest.mark.parametrize(
    ("lost", "bound"),
    [
        (AuditKind.DECISION, {"decision_id": "decision-1"}),
        (AuditKind.CHALLENGE, {"decision_id": "decision-1", "challenge_id": "challenge-1"}),
    ],
    ids=["the decision record", "the record of the mint"],
)
async def test_a_lost_record_is_logged_under_the_ids_of_the_step_it_belonged_to(
    lost: AuditKind, bound: dict[str, str]
) -> None:
    # An operator who finds `audit.write.failed` in the log has to find the call it belongs to.
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    rig.audit.failing_kinds = {lost}

    await rig.control.act(ctx(), BLIND, FIRST)

    (failed,) = rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert failed.context == bound


async def test_the_challenge_id_is_bound_around_every_retry_round() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    challenge = pending(await rig.control.act(ctx(), BLIND, FIRST)).challenge

    waiting = asyncio.ensure_future(rig.control.act(ctx(), BLIND, retry_of(challenge)))
    await rig.clock.advance(LONG_POLL_S)
    answered(waiting)
    await confirm(rig, challenge)

    waits = rig.telemetry.spans_named(SpanName.CHALLENGE_WAIT)
    assert [span.context for span in waits] == [{"challenge_id": "challenge-1"}] * 2
    asked, decided_again = rig.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    confirmed = {"challenge_id": "challenge-1", "decision_id": "decision-2"}
    assert (asked.context, decided_again.context) == ({"decision_id": "decision-1"}, confirmed)
    assert rig.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)[0].context == confirmed


async def test_what_the_path_logs_of_a_run_names_no_entity_and_nothing_that_was_said() -> None:
    # The contract of docs/TELEMETRY.md: the log of a client says what the undo memory made of
    # the run (an outcome and a count), and no field, attribute or bound id anywhere holds an
    # entity id or a person's words. The words go to the call's audit record and nowhere else.
    rig = Rig()
    rig.planner.outcomes.append(plan_of(rig))
    rig.approves(Elm.kitchen_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)
    said = utterance("turn on the kitchen light")

    await rig.fast_path.handle_utterance(ctx(EntryPoint.HANDLE_UTTERANCE), said, FIRST)

    (noted,) = rig.telemetry.events_named(LogEvent.UNDO_REMEMBERED)
    assert noted.fields == {"outcome": UndoOutcome.REMEMBERED, "entity_count": 1}
    events, spans = rig.telemetry.events, rig.telemetry.spans
    written = [
        *(str(v) for event in events for v in (*event.fields.values(), *event.context.values())),
        *(str(v) for span in spans for v in (*span.attributes.values(), *span.context.values())),
    ]
    assert written, "the run left telemetry behind to look at"
    assert not [text for text in written if Elm.kitchen_ceiling in text or said.text in text]
    assert rig.guard.concluded[0].text == said.text

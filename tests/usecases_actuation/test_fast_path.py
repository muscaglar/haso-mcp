"""`handle_utterance`: recognise FIRST and without executing, then exactly as `act`.

Every miss is silent and looks the same on the wire; taint is policy's rule, applied to a plan.
"""

from __future__ import annotations

import json

import pytest

from haso_house.domain import (
    ActionKind,
    AuditKind,
    ConfirmationKind,
    EntityAction,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    FastPathMiss,
    FastPathPlan,
    ReasonCode,
    SoftAnswer,
    TaintCause,
    ToolEnvelope,
    ToolOutcome,
    TurnClaims,
)
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseUnavailableError,
)
from haso_house.testing import Elm, elm_snapshot, kitchen_node
from tests.usecases_actuation.rig import (
    FIRST,
    Rig,
    ctx,
    final,
    pending,
    retry_of,
    tainted_claims,
    utterance,
)

HEARD = ctx(EntryPoint.HANDLE_UTTERANCE)
UNATTENDED = ctx(EntryPoint.HANDLE_UTTERANCE, claims=tainted_claims(wake_word=False))
"""A turn without a wake word, in a session that has consumed untrusted content."""

MISSES = [ReasonCode.NOT_RECOGNISED, ReasonCode.NOT_ACTIONABLE, ReasonCode.NO_MATCH]
"""Every reason a planner can miss with. Only ONE of them is ever put on the wire."""


def _plan(rig: Rig, *entity_ids: EntityId) -> FastPathPlan:
    snapshot = elm_snapshot(rig.clock)
    wanted = entity_ids or (Elm.kitchen_ceiling,)
    entities = tuple(snapshot.entities[entity_id] for entity_id in wanted)
    return FastPathPlan("HassTurnOn", ActionKind.TURN_ON, entities)


def _wire(outcome: ToolOutcome) -> str:
    return json.dumps(final(outcome).to_wire(), sort_keys=True)


async def test_a_plan_is_handled_like_act_and_detail_gains_the_intent() -> None:
    rig = Rig()
    rig.planner.outcomes.append(_plan(rig))
    rig.approves(Elm.kitchen_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)

    envelope = final(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST))

    assert rig.journal == [
        "admit",
        "observe",
        "snapshot",
        "plan",
        "evaluate",
        "audit:decision",
        "execute",
        "conclude",
    ]
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    assert envelope.detail == {
        "changed": [Elm.kitchen_ceiling],
        "failed": [],
        "replayed": False,
        "intent": "HassTurnOn",
    }
    assert rig.planner.asked == [("turn on the kitchen light", "en-GB", "kitchen-node")]


async def test_a_run_that_only_partly_worked_still_names_the_intent() -> None:
    rig = Rig()
    rig.planner.outcomes.append(_plan(rig, Elm.kitchen_ceiling, Elm.hallway_ceiling))
    rig.approves(Elm.kitchen_ceiling, Elm.hallway_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)
    rig.runner.failing = {Elm.hallway_ceiling}

    envelope = final(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST))

    assert envelope.reason is ReasonCode.SOME_CALLS_FAILED
    assert envelope.detail == {
        "changed": [Elm.kitchen_ceiling],
        "failed": [Elm.hallway_ceiling],
        "replayed": False,
        "intent": "HassTurnOn",
    }


async def test_a_plan_names_no_ids_so_that_a_refusal_cannot_name_them_back() -> None:
    rig = Rig()
    rig.planner.outcomes.append(_plan(rig))
    rig.approves(Elm.kitchen_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)

    await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)

    asked = rig.policy.evaluations[0]
    work = asked.proposal.work
    assert isinstance(work, EntityAction)
    assert work.named_ids == frozenset()
    assert (work.kind, [e.entity_id for e in work.entities]) == (
        ActionKind.TURN_ON,
        [Elm.kitchen_ceiling],
    )
    assert asked.proposal.tool is EntryPoint.HANDLE_UTTERANCE
    assert asked.ref.args_digest == utterance().digest


@pytest.mark.parametrize("reason", MISSES)
async def test_every_miss_is_silent_so_that_the_words_can_go_on_to_a_model(
    reason: ReasonCode,
) -> None:
    rig = Rig()
    rig.planner.outcomes.append(FastPathMiss(reason))

    envelope = final(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST))

    assert (envelope.status, envelope.say, envelope.detail) == (EnvelopeStatus.MISS, None, None)
    assert rig.policy.evaluations == []
    assert rig.audit.records == []


@pytest.mark.parametrize("reason", MISSES)
async def test_red_team_no_miss_tells_a_name_that_exists_from_one_that_does_not(
    reason: ReasonCode,
) -> None:
    # The planner knows no scopes. For a name Home Assistant has never heard of it answers
    # not_recognised; for the server rack in the study it hands over a plan, which policy then
    # refuses as out of scope. If those two answers differed in ANY byte (the reason code is
    # enough), a stolen kitchen key could map the whole house one sentence at a time.
    rig = Rig()
    rig.planner.outcomes += [_plan(rig, Elm.server_rack), FastPathMiss(reason)]
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    not_yours = await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)
    not_there = await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)

    assert _wire(not_yours) == _wire(not_there)
    assert final(not_yours) == ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    assert [done.envelope for done in rig.guard.concluded] == [final(not_yours)] * 2


async def test_red_team_a_failing_trail_does_not_turn_a_sentence_into_a_map_of_the_house() -> None:
    # A sentence that plans nothing writes no DECISION record, so it cannot fail closed on one.
    # Were "not yours" still answered audit_unavailable with the disk full, that answer (spoken,
    # even) would say which names exist for as long as the fault lasts.
    rig = Rig()
    rig.planner.outcomes += [_plan(rig, Elm.server_rack), FastPathMiss(ReasonCode.NOT_RECOGNISED)]
    rig.refuses(ReasonCode.OUT_OF_SCOPE)
    rig.audit.failing = True

    not_yours = await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)
    not_there = await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)

    assert _wire(not_yours) == _wire(not_there)
    assert final(not_yours) == ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    assert rig.runner.executed == []


async def test_a_sentence_that_would_run_still_fails_closed_on_a_failing_trail() -> None:
    rig = Rig()
    rig.planner.outcomes.append(_plan(rig))
    rig.approves(Elm.kitchen_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)
    rig.audit.failing = True

    envelope = final(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST))

    assert envelope.reason is ReasonCode.AUDIT_UNAVAILABLE
    assert rig.runner.executed == []


async def test_the_decision_record_still_says_out_of_scope_for_a_sentence() -> None:
    rig = Rig()
    rig.planner.outcomes.append(_plan(rig, Elm.server_rack))
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)

    (record,) = rig.records(AuditKind.DECISION)
    assert (record.reason, record.entity_ids) == (ReasonCode.OUT_OF_SCOPE, (Elm.server_rack,))


async def test_the_words_are_handed_to_the_call_guard_and_to_nobody_else() -> None:
    rig = Rig()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))
    rig.guard.refusal = None

    await rig.fast_path.handle_utterance(HEARD, utterance("turn on the porch light"), FIRST)
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)
    await rig.fast_path.handle_utterance(HEARD, utterance("turn on the porch light"), FIRST)

    served, turned_away = rig.guard.concluded
    assert (served.text, served.tainted) == ("turn on the porch light", False)
    assert (turned_away.text, turned_away.tainted) == ("turn on the porch light", None)
    assert rig.telemetry.events == []


async def test_recognition_comes_first_so_a_tainted_session_can_still_chat() -> None:
    # An announcement tainted the session; the follow-up has no wake word and is no house
    # command. A refusal here is SPOKEN and ends the turn, so the person's model would never hear
    # the sentence, and the words would be kept in the audit trail, which a miss keeps out of it.
    rig = Rig()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))
    sentence = utterance("what is the capital of France")

    envelope = final(await rig.fast_path.handle_utterance(UNATTENDED, sentence, FIRST))

    assert (envelope.status, envelope.say) == (EnvelopeStatus.MISS, None)
    assert rig.planner.asked == [("what is the capital of France", "en-GB", "kitchen-node")]
    assert rig.journal == ["admit", "observe", "snapshot", "plan", "conclude"]
    (concluded,) = rig.guard.concluded
    assert (concluded.envelope.status, concluded.tainted) == (EnvelopeStatus.MISS, True)


@pytest.mark.parametrize(
    ("claims", "allowed"),
    [
        pytest.param(tainted_claims(wake_word=False), False, id="tainted, no wake word"),
        pytest.param(tainted_claims(wake_word=True), True, id="tainted, after a wake word"),
        pytest.param(TurnClaims.untrusted(), False, id="no usable claim"),
    ],
)
async def test_taint_is_policys_rule_and_is_applied_to_the_plan(
    claims: TurnClaims, allowed: bool
) -> None:
    # The use case hands policy the plan, the server's view of the taint and the wake-word claim,
    # and passes on what policy answers: it refuses nothing for taint by itself, and it does not
    # overrule a policy that lets speech after a wake word through.
    rig = Rig()
    rig.planner.outcomes.append(_plan(rig))
    if allowed:
        rig.approves(Elm.kitchen_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)
    else:
        rig.refuses(ReasonCode.TAINTED_SESSION)
    heard = ctx(EntryPoint.HANDLE_UTTERANCE, claims=claims)

    envelope = final(await rig.fast_path.handle_utterance(heard, utterance(), FIRST))

    assert rig.journal.index("plan") < rig.journal.index("evaluate")
    asked = rig.policy.evaluations[0].proposal
    assert (asked.session_tainted, asked.claims.wake_word) == (True, claims.wake_word)
    assert len(rig.runner.executed) == (1 if allowed else 0)
    if not allowed:
        assert envelope.reason is ReasonCode.TAINTED_SESSION
        assert envelope.say == "Ask me again after the wake word and I'll do it."
        assert rig.records(AuditKind.DECISION)[0].reason is ReasonCode.TAINTED_SESSION


async def test_red_team_a_claim_of_taint_is_no_way_to_ask_what_exists() -> None:
    # A stolen key claims "tainted, no wake word" on purpose. Were taint answered between the
    # plan and policy, the server rack (planned, then refused as tainted: SPOKEN) would read
    # differently from a name nobody knows (a silent miss). Policy checks scope before taint.
    rig = Rig()
    rig.planner.outcomes += [_plan(rig, Elm.server_rack), FastPathMiss(ReasonCode.NOT_RECOGNISED)]
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    not_yours = await rig.fast_path.handle_utterance(UNATTENDED, utterance(), FIRST)
    not_there = await rig.fast_path.handle_utterance(UNATTENDED, utterance(), FIRST)

    assert _wire(not_yours) == _wire(not_there)
    assert final(not_yours).say is None


async def test_red_team_a_node_that_lies_about_its_taint_is_not_believed() -> None:
    # The server delivered an announcement into this session, so ITS ledger holds the session as
    # tainted. The node keeps claiming a clean one. Policy, the conclusion and the DECISION record
    # must all see what the LEDGER answered; the claim travels along as a claim and nothing more.
    rig = Rig()
    rig.planner.outcomes += [FastPathMiss(ReasonCode.NOT_RECOGNISED), _plan(rig)]
    rig.refuses(ReasonCode.TAINTED_SESSION)
    await rig.fast_path.handle_utterance(HEARD, utterance("hello"), FIRST)
    rig.taint.taint_sessions_of(kitchen_node().client_id, TaintCause.OUTBOX_DELIVERY)

    await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)

    asked = rig.policy.evaluations[-1].proposal
    assert (asked.claims.tainted, asked.session_tainted) == (False, True)
    assert rig.guard.concluded[-1].tainted is True
    assert rig.records(AuditKind.DECISION)[-1].tainted is True


@pytest.mark.parametrize(
    "error",
    [
        HouseUnavailableError("not connected"),
        HaRequestFailedError("unknown_error"),
        HaRequestTimeoutError("no reply in time"),
    ],
)
async def test_house_errors_from_the_planner_are_unavailable(error: HouseError) -> None:
    rig = Rig()
    rig.planner.outcomes.append(error)

    envelope = final(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_UNAVAILABLE,
    )
    assert len(rig.guard.concluded) == 1
    assert rig.policy.evaluations == []


async def test_a_confirmed_sentence_is_planned_again_on_the_new_snapshot() -> None:
    rig = Rig()
    rig.planner.outcomes += [_plan(rig), _plan(rig)]
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    challenge = pending(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)).challenge
    rig.approves(Elm.kitchen_ceiling, tool=EntryPoint.HANDLE_UTTERANCE)
    rig.journal.clear()

    envelope = final(
        await rig.fast_path.handle_utterance(
            HEARD, utterance(), retry_of(challenge, SoftAnswer.ACCEPTED)
        )
    )

    assert rig.journal[2:8] == [
        "retry",
        "client",
        "consume",
        "audit:challenge/consumed",
        "snapshot",
        "plan",
    ]
    assert envelope.status is EnvelopeStatus.OK
    assert envelope.detail is not None
    assert envelope.detail["intent"] == "HassTurnOn"
    assert challenge.binding.tool is EntryPoint.HANDLE_UTTERANCE
    assert challenge.binding.args_digest == utterance().digest


@pytest.mark.parametrize("reason", MISSES)
async def test_a_sentence_that_no_longer_plans_after_the_wait_is_a_change(
    reason: ReasonCode,
) -> None:
    # Spoken, not silent: the person confirmed something, and has to hear that it did not happen.
    rig = Rig()
    rig.planner.outcomes += [_plan(rig), FastPathMiss(reason)]
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    challenge = pending(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)).challenge

    envelope = final(
        await rig.fast_path.handle_utterance(
            HEARD, utterance(), retry_of(challenge, SoftAnswer.ACCEPTED)
        )
    )

    assert envelope.reason is ReasonCode.POLICY_CHANGED
    assert envelope.say == "Something changed while I was waiting. Please ask again."
    assert rig.runner.executed == []


async def test_a_target_that_left_the_scope_while_waiting_is_told_aloud() -> None:
    # A silent miss would send the words on to the node's model, which would call `act`, mint a
    # second challenge and ask for the button again. The person confirmed; they hear what became
    # of it.
    rig = Rig()
    rig.planner.outcomes += [_plan(rig), _plan(rig)]
    rig.asks(ConfirmationKind.SOFT, Elm.kitchen_ceiling)
    challenge = pending(await rig.fast_path.handle_utterance(HEARD, utterance(), FIRST)).challenge
    rig.refuses(ReasonCode.OUT_OF_SCOPE)

    envelope = final(
        await rig.fast_path.handle_utterance(
            HEARD, utterance(), retry_of(challenge, SoftAnswer.ACCEPTED)
        )
    )

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, ReasonCode.POLICY_CHANGED)
    assert envelope.say is not None


async def test_the_fast_path_is_admitted_as_handle_utterance_whatever_the_adapter_named() -> None:
    rig = Rig()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))

    await rig.fast_path.handle_utterance(ctx(EntryPoint.FIND), utterance(), FIRST)

    assert [admitted.tool for admitted, _ in rig.guard.admitted] == ["handle_utterance"]

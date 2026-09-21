"""A first call: admitted, observed, ONE snapshot, proposed, evaluated, audited, only then run."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import replace

import pytest

from haso_house.domain import (
    AuditKind,
    ChallengeId,
    ClientId,
    ClientKind,
    ConfirmationKind,
    ConfirmationRound,
    DecisionId,
    DecisionOutcome,
    EntityAction,
    EntryPoint,
    EnvelopeStatus,
    HouseService,
    ReasonCode,
    RoutineId,
    RoutineRun,
    SessionId,
    TaintCause,
    Tier,
    ToolEnvelope,
    ToolOutcome,
)
from haso_house.ports import ControlUseCase, FastPathUseCase
from haso_house.testing import Elm, kitchen_node, voice_client
from haso_house.usecases import ControlService
from tests.usecases_actuation.rig import (
    FIRST,
    HASH,
    Rig,
    ctx,
    final,
    routine,
    tainted_claims,
    turn_on,
)


def test_each_service_fits_its_driving_port() -> None:
    rig = Rig()
    control: ControlUseCase = rig.control
    fast_path: FastPathUseCase = rig.fast_path

    assert control is rig.control
    assert fast_path is rig.fast_path


async def test_act_follows_the_fixed_order_and_a_complete_success_says_nothing() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)

    envelope = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert rig.journal == [
        "admit",
        "observe",
        "snapshot",
        "resolve",
        "evaluate",
        "audit:decision",
        "execute",
        "conclude",
    ]
    assert envelope.status is EnvelopeStatus.OK
    assert envelope.say is None
    assert envelope.detail == {"changed": [Elm.kitchen_ceiling], "failed": [], "replayed": False}
    assert [action.entity_ids for action in rig.runner.executed] == [(Elm.kitchen_ceiling,)]


@pytest.mark.parametrize(
    "round_sent",
    [FIRST, ConfirmationRound(challenge_id=ChallengeId("someone-elses-round"))],
    ids=["first-call", "with-a-confirmation-state"],
)
async def test_a_dry_run_is_admitted_charged_decided_and_audited_and_there_it_stops(
    round_sent: ConfirmationRound,
) -> None:
    # A state sent along is ignored: a dry run opens no round, so it continues none, and it
    # never rides free of the rate limit the way a genuine retry does. (The adapter's state seal
    # rejects such a call earlier; the core is safe without it.) The taint ledger is only READ.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    request = replace(turn_on(Elm.kitchen_ceiling), dry_run=True)

    envelope = final(await rig.control.act(ctx(), request, round_sent))

    assert rig.journal == [
        "admit",
        "peek",
        "snapshot",
        "resolve",
        "evaluate",
        "audit:decision",
        "conclude",
    ]
    assert rig.policy.evaluations[0].proposal.dry_run is True
    assert rig.runner.executed == []
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    (record,) = rig.records(AuditKind.DECISION)
    assert (record.dry_run, record.outcome) == (True, DecisionOutcome.APPROVED)
    assert rig.guard.concluded[-1].dry_run is True


async def test_a_dry_run_mints_no_challenge_and_a_refusal_at_the_door_is_silent_too() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    request = replace(turn_on(Elm.lounge_blind), dry_run=True)

    would = final(await rig.control.act(ctx(), request, FIRST))
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)
    limited = final(await rig.control.act(ctx(), request, FIRST))

    assert "try_mint" not in rig.journal and "issue" not in rig.journal
    assert would.detail == {"dry_run": True, "services": [], "would_change": [Elm.lounge_blind],
                            "would_need": "witness", "count": 1}  # fmt: skip
    assert (limited.reason, limited.say) == (ReasonCode.RATE_LIMITED, None)
    assert limited.detail == {"dry_run": True}
    assert [conclusion.dry_run for conclusion in rig.guard.concluded] == [True, True]


@pytest.mark.parametrize(
    ("kind", "names"),
    [(ConfirmationKind.WITNESS, []), (ConfirmationKind.SOFT, [Elm.lounge_blind])],
    ids=["witness-names-nothing", "soft-names-what-the-key-alone-could-change"],
)
async def test_a_dry_run_names_no_entity_a_real_call_would_keep_behind_the_witness_button(
    kind: ConfirmationKind, names: list[str]
) -> None:
    # A real WITNESS round speaks a count and no id until the button is pressed. A dry run that
    # listed them would let a stolen key map its witness scope, area by area, pressing nothing.
    rig = Rig()
    rig.asks(kind, Elm.lounge_blind)
    described = replace(turn_on(area="lounge", domain="cover"), dry_run=True)

    would = final(await rig.control.act(ctx(), described, FIRST))

    assert would.detail is not None
    assert (would.detail["would_change"], would.detail.get("count")) == (
        names,
        1 if kind is ConfirmationKind.WITNESS else None,
    )


async def test_the_proposal_carries_the_key_the_claims_and_the_servers_view_of_taint() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    claims = tainted_claims(wake_word=True)

    await rig.control.act(ctx(claims=claims), turn_on(Elm.kitchen_ceiling), FIRST)

    asked = rig.policy.evaluations[0]
    assert asked.proposal.client == kitchen_node()
    assert asked.proposal.tool is EntryPoint.ACT
    assert asked.proposal.claims is claims
    assert asked.proposal.session_tainted is True
    assert asked.proposal.decision_id == DecisionId("decision-1")
    assert asked.proof is None
    assert asked.ref.request_id == "request-1"
    assert asked.ref.idempotency_key == "turn-1-call-1"
    assert asked.ref.args_digest == turn_on(Elm.kitchen_ceiling).digest


def _act(rig: Rig) -> Awaitable[ToolOutcome]:
    return rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)


def _run_routine(rig: Rig) -> Awaitable[ToolOutcome]:
    return rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), FIRST)


@pytest.mark.parametrize("call", [_act, _run_routine], ids=["act", "run_routine"])
async def test_red_team_a_node_that_lies_about_its_taint_is_not_believed(
    call: Callable[[Rig], Awaitable[ToolOutcome]],
) -> None:
    # The server delivered an announcement into this session, so ITS ledger holds the session as
    # tainted. The node keeps claiming a clean one. A claim can only RAISE: policy, the conclusion
    # and the DECISION record must all see what the LEDGER answered, never the claim.
    rig = Rig()
    rig.refuses(ReasonCode.UNSUPPORTED_ACTION)
    rig.refuses(ReasonCode.TAINTED_SESSION)
    await call(rig)
    rig.taint.taint_sessions_of(kitchen_node().client_id, TaintCause.OUTBOX_DELIVERY)

    await call(rig)

    before, after = (asked.proposal for asked in rig.policy.evaluations)
    assert (before.claims.tainted, before.session_tainted) == (False, False)
    assert (after.claims.tainted, after.session_tainted) == (False, True)
    assert [done.tainted for done in rig.guard.concluded] == [False, True]
    assert [record.tainted for record in rig.records(AuditKind.DECISION)] == [False, True]


async def test_named_ids_are_exactly_the_entity_ids_the_caller_wrote_out() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling, Elm.hallway_ceiling)
    rig.approves(Elm.kitchen_ceiling)

    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling, Elm.hallway_ceiling), FIRST)
    await rig.control.act(ctx(), turn_on(domain="light"), FIRST)

    named, described = (asked.proposal.work for asked in rig.policy.evaluations)
    assert isinstance(named, EntityAction)
    assert isinstance(described, EntityAction)
    assert named.named_ids == {Elm.kitchen_ceiling, Elm.hallway_ceiling}
    assert described.named_ids == frozenset()
    assert {entity.area_id for entity in described.entities} == {"kitchen"}


async def test_the_callers_area_comes_from_its_key_and_never_from_an_argument() -> None:
    rig = Rig()
    rig.approves(Elm.lounge_lamp)
    lounge = voice_client("lounge-node", area="lounge")

    await rig.control.act(ctx(client=lounge), turn_on(domain="light"), FIRST)

    assert rig.lookup.asked_for == [lounge]
    work = rig.policy.evaluations[0].proposal.work
    assert isinstance(work, EntityAction)
    assert {entity.area_id for entity in work.entities} == {"lounge"}


async def test_a_refusal_from_admit_is_concluded_and_nothing_else_happens() -> None:
    rig = Rig()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.SCOPE_MISSING)

    envelope = await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)

    assert envelope is rig.guard.refusal
    assert rig.journal == ["admit", "conclude"]
    assert rig.audit.records == []
    concluded = rig.guard.concluded[0]
    assert (concluded.envelope, concluded.tainted, concluded.text) == (envelope, None, None)


async def test_every_call_is_admitted_as_the_tool_it_really_is() -> None:
    # A context mislabelled by an adapter must not be admitted under another tool's scope.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.approves(Elm.goodnight, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)

    await rig.control.act(ctx(EntryPoint.FIND), turn_on(Elm.kitchen_ceiling), FIRST)
    await rig.control.run_routine(ctx(EntryPoint.FIND), routine(), FIRST)

    assert [admitted.tool for admitted, _ in rig.guard.admitted] == ["act", "run_routine"]
    assert [done.ctx.tool for done in rig.guard.concluded] == ["act", "run_routine"]
    assert [record.tool for record in rig.audit.records] == ["act", "run_routine"]


async def test_the_conclusion_carries_what_the_taint_ledger_answered_and_no_text() -> None:
    rig = Rig()
    rig.refuses(ReasonCode.TAINTED_SESSION)

    envelope = await rig.control.act(
        ctx(claims=tainted_claims(wake_word=True)), turn_on(Elm.kitchen_ceiling), FIRST
    )

    concluded = rig.guard.concluded
    assert len(concluded) == 1
    assert (concluded[0].envelope, concluded[0].tainted, concluded[0].text) == (
        envelope,
        True,
        None,
    )


async def test_the_decision_record_says_who_what_and_why_before_anything_runs() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling, Elm.hallway_ceiling)

    await rig.control.act(ctx(), turn_on(Elm.hallway_ceiling, Elm.kitchen_ceiling), FIRST)

    (record,) = rig.records(AuditKind.DECISION)
    assert record.at == rig.clock.now()
    assert record.request_id == "request-1"
    assert (record.client_id, record.client_kind) == (ClientId("kitchen-node"), ClientKind.VOICE)
    assert record.session_id == SessionId("session-1")
    assert record.tool is EntryPoint.ACT
    assert record.decision_id == DecisionId("decision-1")
    assert (record.outcome, record.reason) == (DecisionOutcome.APPROVED, None)
    assert record.tier is Tier.KEY_ALONE
    assert record.entity_ids == (Elm.hallway_ceiling, Elm.kitchen_ceiling)
    assert record.services == ("light.turn_on",)
    assert (record.policy_hash, record.serial) == (HASH, 7)
    assert (record.tainted, record.wake_word, record.challenge_id) == (False, True, None)


async def test_run_routine_proposes_the_routine_and_says_its_own_sentence() -> None:
    rig = Rig()
    rig.approves(Elm.goodnight, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)

    envelope = final(await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine(), FIRST))

    assert rig.journal == [
        "admit",
        "observe",
        "snapshot",
        "evaluate",
        "audit:decision",
        "execute",
        "conclude",
    ]
    assert rig.policy.evaluations[0].proposal.work == RoutineRun(RoutineId("goodnight"))
    assert rig.policy.evaluations[0].ref.args_digest == routine().digest
    assert envelope.status is EnvelopeStatus.OK
    assert envelope.say == "Good night."
    assert envelope.detail == {"routine": "goodnight", "replayed": False}
    (record,) = rig.records(AuditKind.DECISION)
    assert record.entity_ids == (Elm.goodnight,)
    assert record.services == ("script.turn_on",)


def test_the_routines_cannot_be_left_out_when_the_service_is_composed() -> None:
    # No port carries a routine's sentence. With a default, a composition root that forgot the
    # routines would build a service that runs "goodnight" and says nothing, and nothing fails.
    routines = inspect.signature(ControlService).parameters["routines"]

    assert routines.kind is inspect.Parameter.KEYWORD_ONLY
    assert routines.default is inspect.Parameter.empty


async def test_a_routine_nobody_gave_a_sentence_for_succeeds_silently() -> None:
    rig = Rig()
    rig.approves(Elm.goodnight, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)

    envelope = final(
        await rig.control.run_routine(ctx(EntryPoint.RUN_ROUTINE), routine("unlisted"), FIRST)
    )

    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)

"""Telemetry: `decision_id` and `challenge_id` are bound for what runs below, and nothing else.

The one thing the use cases ever report themselves is an audit write that HANGS (the sink cannot
report what it never finished); `test_audit_before_act` covers that.
"""

from __future__ import annotations

import asyncio

from haso_house.domain.audit import AuditKind
from haso_house.domain.challenges import LONG_POLL_S, ConfirmationKind
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.testing.elm_cottage import Elm
from tests.usecases_actuation.rig import FIRST, Rig, answered, ctx, pending, retry_of, turn_on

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


async def test_the_use_cases_emit_no_log_events_spans_or_metrics_of_their_own() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, Elm.lounge_blind)
    challenge = pending(await rig.control.act(ctx(), BLIND, FIRST)).challenge
    await rig.clock.advance(1)  # evidence only counts when it is observed AFTER the mint
    evidence = rig.press_the_button()
    rig.approves(
        Elm.lounge_blind, service=HouseService.COVER_OPEN, tier=Tier.WITNESS, proof=evidence
    )

    await rig.control.act(ctx(), BLIND, retry_of(challenge))

    assert rig.telemetry.events == []
    assert rig.telemetry.metrics == []
    # The three spans below are the doubles', opened where the real collaborators open theirs.
    assert [span.name for span in rig.telemetry.spans] == [
        SpanName.POLICY_EVALUATE,
        SpanName.CHALLENGE_WAIT,
        SpanName.POLICY_EVALUATE,
        SpanName.EXECUTOR_EXECUTE,
    ]

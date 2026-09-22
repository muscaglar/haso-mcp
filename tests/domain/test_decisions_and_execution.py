from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain import (
    ActuationRef,
    Approved,
    CallContext,
    CallStatus,
    Client,
    ConfirmationKind,
    DecisionId,
    DecisionOutcome,
    EntityAction,
    EntityId,
    EntityOutcome,
    EntityVerdict,
    ExecutionReport,
    HouseService,
    KeyCheck,
    NeedsConfirmation,
    PolicyExplanation,
    PolicyHash,
    ProposedAction,
    ReasonCode,
    Refused,
    RoutineRun,
    ServiceCall,
    Tier,
    TurnClaims,
    outcome_of,
)
from haso_house.testing import (
    Elm,
    approval_authority,
    approved_action,
)

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
DECISION = DecisionId("decision-1")


def _outcome(entity_id: str, status: CallStatus) -> EntityOutcome:
    return EntityOutcome(EntityId(entity_id), HouseService.LIGHT_TURN_ON, status)


def _report(*outcomes: EntityOutcome, replayed: bool = False) -> ExecutionReport:
    return ExecutionReport(DECISION, outcomes, NOW, NOW + timedelta(seconds=1), replayed)


_POLICY_INPUT = (ProposedAction, EntityAction, RoutineRun)
_EXECUTION_NAMES = tuple(spec.name for spec in fields(ActuationRef))


@pytest.mark.parametrize(
    ("classes", "forbidden"),
    [
        # Speaker identity is a personalisation hint: no decision, claim or context can carry it.
        ((*_POLICY_INPUT, TurnClaims, CallContext), ("speaker", "identity", "voice")),
        # The key and the digest travel in an ActuationRef, so `policy_explain` and the reach
        # generator can ask the engine the same question without inventing a key.
        (_POLICY_INPUT, _EXECUTION_NAMES),
        # What is logged and audited about a caller holds nothing a key could be rebuilt from.
        ((Client, KeyCheck), ("key_hash", "sha", "secret", "token")),
        # An explanation describes a decision; it holds no approval and nothing executable.
        ((PolicyExplanation, EntityVerdict), ("action", "approval", "seal")),
    ],
    ids=["no speaker", "nothing about execution", "no key material", "nothing executable"],
)
def test_a_value_has_no_field_for_what_it_must_never_carry(
    classes: tuple[type, ...], forbidden: tuple[str, ...]
) -> None:
    names = {spec.name for cls in classes for spec in fields(cls)}

    assert not {name for name in names if any(word in name for word in forbidden)}


def test_each_decision_names_its_outcome() -> None:
    _, minter = approval_authority()
    action = approved_action(
        minter, (ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,)),)
    )
    pending = NeedsConfirmation(
        DECISION,
        ConfirmationKind.WITNESS,
        Tier.WITNESS,
        (Elm.lounge_blind,),
        PolicyHash("h"),
        "Press.",
    )

    assert outcome_of(Approved(action)) is DecisionOutcome.APPROVED
    assert outcome_of(pending) is DecisionOutcome.NEEDS_CONFIRMATION
    assert (
        outcome_of(Refused(DECISION, ReasonCode.NEVER_TIER, Tier.NEVER)) is DecisionOutcome.REFUSED
    )


def test_a_complete_report_lists_every_entity_as_executed() -> None:
    report = _report(
        _outcome("light.kitchen_ceiling", CallStatus.EXECUTED),
        _outcome("light.kitchen_counter", CallStatus.EXECUTED),
    )

    assert report.is_complete
    assert not report.is_total_failure
    assert report.executed_ids == ("light.kitchen_ceiling", "light.kitchen_counter")
    assert report.failed_ids == ()


def test_a_partial_report_separates_what_changed_from_what_did_not() -> None:
    report = _report(
        _outcome("light.kitchen_ceiling", CallStatus.EXECUTED),
        _outcome("light.kitchen_counter", CallStatus.TIMED_OUT),
        _outcome("light.kitchen_table", CallStatus.FAILED),
    )

    assert not report.is_complete
    assert not report.is_total_failure
    assert report.executed_ids == ("light.kitchen_ceiling",)
    assert report.failed_ids == ("light.kitchen_counter", "light.kitchen_table")


def test_an_entity_with_one_failed_call_among_several_counts_as_failed_once() -> None:
    report = _report(
        _outcome("light.kitchen_ceiling", CallStatus.EXECUTED),
        _outcome("light.kitchen_ceiling", CallStatus.BLOCKED),
    )

    assert report.executed_ids == ()
    assert report.failed_ids == ("light.kitchen_ceiling",)
    assert report.is_total_failure

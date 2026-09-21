from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime, timedelta

from haso_house.domain.actions import ActionKind
from haso_house.domain.approved import ActuationRef
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.decisions import (
    Approved,
    DecisionOutcome,
    EntityAction,
    EntityVerdict,
    NeedsConfirmation,
    PolicyExplanation,
    ProposedAction,
    ReachEntry,
    Refused,
    RoutineRun,
    ValueAdjustment,
    VerdictRule,
    outcome_of,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.execution import CallStatus, EntityOutcome, ExecutionReport
from haso_house.domain.ids import ClientId, DecisionId, EntityId, PolicyHash, RoutineId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import (
    approval_authority,
    approved_action,
    clean_claims,
    make_entity,
)
from haso_house.testing.elm_cottage import Elm, elm_policy, kitchen_node

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
DECISION = DecisionId("decision-1")


def _outcome(entity_id: str, status: CallStatus) -> EntityOutcome:
    return EntityOutcome(EntityId(entity_id), HouseService.LIGHT_TURN_ON, status)


def _report(*outcomes: EntityOutcome, replayed: bool = False) -> ExecutionReport:
    return ExecutionReport(DECISION, outcomes, NOW, NOW + timedelta(seconds=1), replayed)


def _proposal(work: EntityAction | RoutineRun) -> ProposedAction:
    return ProposedAction(DECISION, kitchen_node(), EntryPoint.ACT, clean_claims(), False, work)


def test_the_policy_input_has_no_field_that_could_carry_a_speaker() -> None:
    names = {f.name for cls in (ProposedAction, EntityAction, RoutineRun) for f in fields(cls)}

    assert not {
        name for name in names if "speaker" in name or "identity" in name or "voice" in name
    }
    assert {"client", "claims", "session_tainted", "work", "entities", "routine"} <= names


def test_nothing_about_execution_is_put_to_the_policy_engine() -> None:
    # The idempotency key and the argument digest travel in an ActuationRef, so an explanation
    # or the reach generator can ask the same question without inventing a key.
    names = {f.name for cls in (ProposedAction, EntityAction, RoutineRun) for f in fields(cls)}

    assert not names & {f.name for f in fields(ActuationRef)}


def test_a_proposal_is_an_action_on_entities_or_the_run_of_a_routine() -> None:
    ceiling = make_entity("light.kitchen_ceiling", area="kitchen")
    action = EntityAction(
        ActionKind.TURN_ON, (ceiling,), named_ids=frozenset({Elm.kitchen_ceiling})
    )

    assert _proposal(action).work is action
    assert EntityAction(ActionKind.TURN_ON, (ceiling,)).named_ids == frozenset()
    assert _proposal(RoutineRun(RoutineId("goodnight"))).work == RoutineRun(RoutineId("goodnight"))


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


def test_a_refusal_names_blocked_targets_only_when_the_engine_chose_to() -> None:
    assert Refused(DECISION, ReasonCode.OUT_OF_SCOPE).blocked == ()


def test_an_explanation_describes_a_decision_and_holds_nothing_executable() -> None:
    explanation = PolicyExplanation(
        outcome=DecisionOutcome.NEEDS_CONFIRMATION,
        tier=Tier.WITNESS,
        reason=ReasonCode.WITNESS_REQUIRED,
        confirmation=ConfirmationKind.WITNESS,
        verdicts=(EntityVerdict(Elm.lounge_blind, Tier.WITNESS, VerdictRule.WITNESS_SERVICE),),
        policy_serial=7,
        services=(HouseService.COVER_OPEN,),
    )

    assert explanation.services == (HouseService.COVER_OPEN,)
    assert explanation.adjustment is None
    assert not {name for name in PolicyExplanation.__dataclass_fields__ if "action" in name}
    assert (
        ReachEntry(
            ClientId("kitchen-node"),
            Elm.kitchen_ceiling,
            HouseService.LIGHT_TURN_ON,
            VerdictRule.KEY_ALONE_AREA,
        ).bounds
        is None
    )


def test_an_explanation_carries_what_the_reach_list_needs() -> None:
    heating = elm_policy().clamps[0]
    verdict = EntityVerdict(
        Elm.lounge_thermostat, Tier.KEY_ALONE, VerdictRule.KEY_ALONE_AREA, clamp=heating
    )
    explanation = PolicyExplanation(
        outcome=DecisionOutcome.APPROVED,
        tier=Tier.KEY_ALONE,
        reason=None,
        confirmation=None,
        verdicts=(verdict,),
        policy_serial=7,
        services=(HouseService.CLIMATE_SET_TEMPERATURE,),
        adjustment=ValueAdjustment("elm.heating", 28.0, 21.0),
    )
    entry = ReachEntry(
        ClientId("kitchen-node"),
        Elm.goodnight,
        HouseService.SCRIPT_TURN_ON,
        VerdictRule.KEY_ALONE_ROUTINE,
        routine=RoutineId("goodnight"),
    )

    assert explanation.verdicts[0].clamp is heating
    assert explanation.adjustment is not None
    assert explanation.adjustment.applied == 21.0
    assert entry.routine == "goodnight"
    assert VerdictRule.NO_CLAMP.value == "no_clamp"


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


def test_a_replayed_report_says_so() -> None:
    assert _report(_outcome("light.kitchen_ceiling", CallStatus.EXECUTED), replayed=True).replayed

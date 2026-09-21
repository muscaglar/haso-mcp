"""Red team: whatever a key is approved for, it cannot confirm itself, and both layers agree.

The sweeps here ask the real engine about EVERY entity of Elm Cottage under EVERY action kind,
and both routines, and really execute whatever it approves. Nothing is assumed about which
entities those are: the golden reach list pins that. What is asserted is what must hold for all
of them.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from haso_house.domain.actions import ActionKind, TargetSelector
from haso_house.domain.clients import Client
from haso_house.domain.decisions import Approved, Refused
from haso_house.domain.evidence import ConfirmationProof, EventOrigin, Evidence, EvidenceKind
from haso_house.domain.execution import CallStatus, ExecutionReport
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.domain.tiers import Tier
from haso_house.ports.challenges import ChallengeMismatchError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import approved_action
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, Elm, kitchen_node
from haso_house.witness import MIN_SETTLE_S
from tests.integration_core.conftest import Core, lounge_node_with_a_button

KITCHEN = kitchen_node()
LOUNGE = lounge_node_with_a_button()
PROBE_VALUES: Mapping[ActionKind, float | str] = {
    ActionKind.SET_BRIGHTNESS: 50.0,
    ActionKind.SET_TEMPERATURE: 20.0,
    ActionKind.SET_HVAC_MODE: "heat",
    ActionKind.SET_VOLUME: 20.0,
    ActionKind.SET_POSITION: 50.0,
}
"""A value for the kinds that are meaningless without one; each lies inside Elm's clamps."""


async def _run_everything_approved(
    core: Core, client: Client, proof: ConfirmationProof | None = None
) -> list[tuple[Approved, ExecutionReport]]:
    """Ask for every entity under every kind, and both routines; execute whatever is approved."""
    requests = [
        core.act(kind, TargetSelector(entity_ids=(entity_id,)), PROBE_VALUES.get(kind))
        for entity_id in sorted(core.snapshot().entities)
        for kind in ActionKind
    ]
    requests += [core.routine(routine.routine_id) for routine in core.policy.routines]
    ran: list[tuple[Approved, ExecutionReport]] = []
    for request in requests:
        decision = core.decide(client, request, proof)
        if isinstance(decision, Approved):
            ran.append((decision, await core.execute(decision.action)))
    return ran


def _a_press_of_the_kitchen_button(core: Core) -> Evidence:
    """What the witness hands in for a genuine press seen just now."""
    return Evidence(
        EvidenceKind.ENTITY_EDGE,
        KITCHEN.client_id,
        KITCHEN_BUTTON,
        Elm.kitchen_button,
        core.clock.now(),
        EventOrigin.LOCAL,
    )


async def test_nothing_the_kitchen_key_can_do_alone_presses_its_own_witness(core: Core) -> None:
    open_the_blind = core.act(ActionKind.OPEN, TargetSelector(entity_ids=(Elm.lounge_blind,)))
    await core.clock.advance(MIN_SETTLE_S)  # the button has rested: a press would count now
    challenge = core.open_challenge(KITCHEN, open_the_blind)
    await core.clock.advance(2)

    ran = await _run_everything_approved(core, KITCHEN)
    await core.clock.settle()

    touched = {entity_id for decision, _ in ran for entity_id in decision.action.entity_ids}
    assert {Elm.kitchen_ceiling, Elm.kitchen_speaker, Elm.hallway_ceiling, Elm.goodnight} <= touched
    assert all(report.is_complete for _, report in ran)
    assert core.state(Elm.kitchen_button) == "off"
    assert core.telemetry.total(MetricName.WITNESS_EVIDENCE) == 0  # no press was even examined
    assert await core.book.wait_for_evidence(challenge.challenge_id, 0.0) is False
    with pytest.raises(ChallengeMismatchError):
        core.book.consume(challenge.challenge_id)

    core.house.press(Elm.kitchen_button)  # the challenge was open all along: a finger closes it
    await core.clock.settle()
    assert await core.book.wait_for_evidence(challenge.challenge_id, 0.0) is True


async def test_whatever_the_engine_approves_the_facade_lets_through(core: Core) -> None:
    ran = await _run_everything_approved(core, KITCHEN)
    ran += await _run_everything_approved(core, LOUNGE)
    ran += await _run_everything_approved(core, KITCHEN, _a_press_of_the_kitchen_button(core))

    assert {decision.action.tier for decision, _ in ran} == {Tier.KEY_ALONE, Tier.WITNESS}
    statuses = {outcome.status for _, report in ran for outcome in report.outcomes}
    assert statuses == {CallStatus.EXECUTED}
    assert core.telemetry.events_named(LogEvent.HA_VOICE_BLOCKED) == []
    assert core.facade_blocks() == 0
    assert core.state(Elm.lounge_blind) == "open"  # the witnessed sweep really reached the house


async def test_an_approval_that_went_round_the_engine_is_stopped_by_the_facade(core: Core) -> None:
    core.facade_block_expected = True
    door_release = TargetSelector(entity_ids=(Elm.door_release,))
    refused = core.decide(KITCHEN, core.act(ActionKind.TURN_ON, door_release))
    assert isinstance(refused, Refused)
    assert refused.reason is ReasonCode.NEVER_TIER

    call = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.door_release,))
    forged = approved_action(core.minter, (call,), approved_at=core.clock.now())
    report = await core.execute(forged)

    (outcome,) = report.outcomes
    assert (outcome.status, outcome.error_code) == (CallStatus.BLOCKED, "elm.door_release")
    assert core.state(Elm.door_release) == "off"
    assert core.link.service_calls == ()
    (blocked,) = core.telemetry.events_named(LogEvent.HA_VOICE_BLOCKED)
    assert blocked.fields == {"rule_id": "elm.door_release", "service": call.service}
    assert core.facade_blocks() == 1

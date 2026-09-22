"""What only the wired core can show: nothing of this can be reached through the server.

The ledger never hands one client's evidence to another, so only here can the ENGINE be shown to
refuse it; and only here can Home Assistant restart between two entities of one execution. The
lounge node has a button of its own here (see `conftest`), so its press is real evidence. What a
client can reach (a key alone, a witness round, a press that is no evidence, the span tree) is
tested once, through the real server, in `tests/e2e`.
"""

from __future__ import annotations

from haso_house.domain import (
    ActionKind,
    ActRequest,
    Approved,
    AuditKind,
    CallService,
    CallStatus,
    EntityId,
    Evidence,
    FetchRegistries,
    ReasonCode,
    Refused,
    RegistryChanged,
    StateChanged,
    TargetSelector,
    Tier,
)
from haso_house.testing import LOUNGE_BUTTON, Elm, kitchen_node
from haso_house.witness import MIN_SETTLE_S
from tests.integration_core.conftest import Core, lounge_node_with_a_button

KITCHEN = kitchen_node()
LOUNGE = lounge_node_with_a_button()
COUNTER = EntityId("light.kitchen_counter")
KITCHEN_LIGHTS = (Elm.kitchen_ceiling, COUNTER, EntityId("light.kitchen_table"))
LOUNGE_BUTTON_ID = EntityId("binary_sensor.lounge_confirm_button")


def _open_the_lounge_blind(core: Core) -> ActRequest:
    return core.act(ActionKind.OPEN, TargetSelector(entity_ids=(Elm.lounge_blind,)))


async def test_a_proof_the_lounge_node_earned_opens_nothing_for_the_kitchen_key(
    core: Core,
) -> None:
    """The engine's own check, should the ledger ever hand out another client's evidence."""
    lounge_asks, kitchen_asks = _open_the_lounge_blind(core), _open_the_lounge_blind(core)
    await core.clock.advance(MIN_SETTLE_S)
    earned = core.open_challenge(LOUNGE, lounge_asks)
    await core.clock.advance(2)
    core.house.press(LOUNGE_BUTTON_ID)
    await core.clock.settle()
    proof = core.book.consume(earned.challenge_id).proof
    assert isinstance(proof, Evidence)
    assert (proof.client_id, proof.witness) == (LOUNGE.client_id, LOUNGE_BUTTON)

    stolen = core.decide(KITCHEN, kitchen_asks, proof)

    assert isinstance(stolen, Refused), stolen
    assert stolen.reason is ReasonCode.CHALLENGE_MISMATCH
    honest = core.decide(LOUNGE, lounge_asks, proof)  # the control: a good proof, for its owner
    assert isinstance(honest, Approved), honest
    assert honest.action.tier is Tier.WITNESS


async def test_a_restart_between_two_entities_costs_the_second_one_and_is_never_retried(
    core: Core,
) -> None:
    lights = TargetSelector(entity_ids=(Elm.kitchen_ceiling, COUNTER))
    decision = core.decide(KITCHEN, core.act(ActionKind.TURN_ON, lights))
    assert isinstance(decision, Approved), decision
    restarts: list[StateChanged] = []

    def restart_after_the_first_light(event: StateChanged | RegistryChanged) -> None:
        if isinstance(event, StateChanged) and not restarts:
            restarts.append(event)
            core.link.disconnect()
            core.link.hold(FetchRegistries)  # a restarted Home Assistant is slow to answer
            core.link.reconnect()

    core.house.subscribe(restart_after_the_first_light)

    report = await core.execute(decision.action)

    (kept,), (lost,) = report.executed_ids, report.failed_ids  # whichever light came second
    (outcome,) = [outcome for outcome in report.outcomes if outcome.entity_id == lost]
    assert (outcome.status, outcome.error_code) == (CallStatus.UNAVAILABLE, "house_not_synced")
    (record,) = core.audit.of_kind(AuditKind.EXECUTION)
    assert (record.entity_ids, record.failed_ids) == ((kept,), (lost,))

    core.link.release(FetchRegistries)
    await core.clock.advance(120)

    assert core.snapshot().generation == 2
    assert (core.state(kept), core.state(lost)) == ("on", "off")
    assert len([asked for asked in core.link.asked if isinstance(asked, CallService)]) == 1
    # ...and the graph is whole again: asked anew, the lost light comes on.
    again = core.decide(KITCHEN, core.act(ActionKind.TURN_ON, TargetSelector(entity_ids=(lost,))))
    assert isinstance(again, Approved), again
    assert (await core.execute(again.action)).is_complete
    assert core.state(lost) == "on"

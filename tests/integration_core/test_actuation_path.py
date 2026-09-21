"""One request at a time along the real actuation path: resolve, decide, confirm, execute.

The kitchen node turns on its own lights with its key alone, opens the lounge blind only after a
press of ITS button that the server saw for itself, and loses one entity, and nothing else, when
Home Assistant restarts half way through an execution. The lounge node has a button of its own
here (see `conftest`), so a press in the lounge is real evidence, for the wrong client.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from haso_house.domain.actions import ActionKind, ActRequest, TargetSelector
from haso_house.domain.audit import AuditKind
from haso_house.domain.challenges import LONG_POLL_S, Challenge
from haso_house.domain.decisions import Approved, Refused
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import EventOrigin, Evidence
from haso_house.domain.execution import CallStatus, ExecutionReport
from haso_house.domain.ha_requests import CallService, FetchRegistries
from haso_house.domain.house_events import RegistryChanged, StateChanged
from haso_house.domain.ids import EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.ports.challenges import ChallengeMismatchError
from haso_house.ports.telemetry_events import SpanName
from haso_house.ports.telemetry_labels import EvidenceVerdict
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, LOUNGE_BUTTON, Elm, kitchen_node
from haso_house.witness import MIN_SETTLE_S
from tests.integration_core.conftest import Core, lounge_node_with_a_button

KITCHEN = kitchen_node()
LOUNGE = lounge_node_with_a_button()
COUNTER = EntityId("light.kitchen_counter")
KITCHEN_LIGHTS = (Elm.kitchen_ceiling, COUNTER, EntityId("light.kitchen_table"))
LOUNGE_BUTTON_ID = EntityId("binary_sensor.lounge_confirm_button")


async def _turn_on_the_kitchen_lights(core: Core) -> tuple[Approved, ExecutionReport]:
    """A person in the kitchen says "turn on the lights": no area, so the node's own room."""
    request = core.act(ActionKind.TURN_ON, TargetSelector(domain="light"))
    decision = core.decide(KITCHEN, request)
    assert isinstance(decision, Approved), decision
    return decision, await core.execute(decision.action)


async def test_the_key_alone_turns_on_the_kitchen_lights_and_the_execution_is_on_the_trail(
    core: Core,
) -> None:
    decision, report = await _turn_on_the_kitchen_lights(core)

    assert decision.action.tier is Tier.KEY_ALONE
    assert report.executed_ids == KITCHEN_LIGHTS
    assert report.is_complete
    assert [core.state(light) for light in KITCHEN_LIGHTS] == ["on", "on", "on"]
    mirrored = [core.snapshot().state(light) for light in KITCHEN_LIGHTS]
    assert [state and state.state for state in mirrored] == ["on", "on", "on"]
    (record,) = core.audit.of_kind(AuditKind.EXECUTION)
    assert record.client_id == KITCHEN.client_id
    assert record.decision_id == decision.action.decision_id
    assert record.tier is Tier.KEY_ALONE
    assert record.entity_ids == KITCHEN_LIGHTS
    assert record.failed_ids == ()
    assert record.services == ("light.turn_on",)


async def test_one_request_reads_as_one_trace_with_a_call_span_per_entity(core: Core) -> None:
    with core.telemetry.span(SpanName.TOOL_CALL) as tool_call:  # what the adapter will open
        await _turn_on_the_kitchen_lights(core)

    (resolve,) = core.telemetry.spans_named(SpanName.RESOLVER_RESOLVE)
    (evaluate,) = core.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (execute,) = core.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    calls = core.telemetry.spans_named(SpanName.EXECUTOR_CALL)
    assert resolve.parent is tool_call
    assert evaluate.parent is tool_call
    assert execute.parent is tool_call  # the run is the executor's OWN task, and still nests
    assert [call.parent for call in calls] == [execute, execute, execute]
    assert all(span.finished and span.error_type is None for span in core.telemetry.spans)


def _open_the_lounge_blind(core: Core) -> ActRequest:
    return core.act(ActionKind.OPEN, TargetSelector(entity_ids=(Elm.lounge_blind,)))


async def test_a_press_of_the_kitchen_button_after_the_request_opens_the_lounge_blind(
    core: Core,
) -> None:
    request = _open_the_lounge_blind(core)
    await core.clock.advance(MIN_SETTLE_S)
    challenge = core.open_challenge(KITCHEN, request)
    core.book.retry(challenge.challenge_id, KITCHEN.client_id, EntryPoint.ACT, request.digest)
    held = asyncio.ensure_future(core.book.wait_for_evidence(challenge.challenge_id, LONG_POLL_S))
    await core.clock.advance(2)

    core.house.press(Elm.kitchen_button)

    assert await core.promptly(held) is True  # the press ends the long-poll; no time passes
    closed = core.book.consume(challenge.challenge_id)
    assert isinstance(closed.proof, Evidence)
    assert closed.proof.witness == KITCHEN_BUTTON

    decision = core.decide(KITCHEN, request, closed.proof)  # on a FRESH snapshot
    assert isinstance(decision, Approved), decision
    assert decision.action.tier is Tier.WITNESS
    assert decision.action.entity_ids == challenge.binding.entity_ids
    assert decision.action.policy_hash == challenge.binding.policy_hash
    report = await core.execute(decision.action)

    assert report.executed_ids == (Elm.lounge_blind,)
    assert core.state(Elm.lounge_blind) == "open"
    (record,) = core.audit.of_kind(AuditKind.EXECUTION)
    assert record.evidence_entity == Elm.kitchen_button


type Press = Callable[[Core, ActRequest], Awaitable[Challenge]]


async def _pressed_before_the_request(core: Core, request: ActRequest) -> Challenge:
    core.house.press(Elm.kitchen_button)
    await core.clock.settle()
    return core.open_challenge(KITCHEN, request)


async def _pressed_before_but_examined_after_the_request(
    core: Core, request: ActRequest
) -> Challenge:
    core.house.press(Elm.kitchen_button)  # the watcher has not had its turn yet
    return core.open_challenge(KITCHEN, request)


async def _pressed_with_a_remote_origin(core: Core, request: ActRequest) -> Challenge:
    challenge = core.open_challenge(KITCHEN, request)
    await core.clock.advance(2)
    core.house.press(Elm.kitchen_button, origin=EventOrigin.REMOTE)
    return challenge


async def _pressed_the_lounge_button(core: Core, request: ActRequest) -> Challenge:
    challenge = core.open_challenge(KITCHEN, request)
    await core.clock.advance(2)
    core.house.press(LOUNGE_BUTTON_ID)  # a genuine press: evidence, but the LOUNGE node's
    return challenge


@pytest.mark.parametrize(
    ("press", "verdict"),
    [
        pytest.param(
            _pressed_before_the_request, EvidenceVerdict.NO_PENDING_CHALLENGE, id="too-early"
        ),
        pytest.param(
            _pressed_before_but_examined_after_the_request,
            EvidenceVerdict.OUTSIDE_WINDOW,
            id="too-early-seen-late",
        ),
        pytest.param(_pressed_with_a_remote_origin, EvidenceVerdict.NOT_LOCAL, id="remote"),
        pytest.param(
            _pressed_the_lounge_button,
            EvidenceVerdict.NO_PENDING_CHALLENGE,
            id="another-clients-button",
        ),
    ],
)
async def test_any_other_press_leaves_the_challenge_without_a_proof(
    core: Core, press: Press, verdict: EvidenceVerdict
) -> None:
    request = _open_the_lounge_blind(core)
    await core.clock.advance(MIN_SETTLE_S)

    challenge = await press(core, request)
    await core.clock.settle()

    assert await core.book.wait_for_evidence(challenge.challenge_id, 0.0) is False
    with pytest.raises(ChallengeMismatchError):
        core.book.consume(challenge.challenge_id)
    seen = core.telemetry.total
    assert seen(MetricName.WITNESS_EVIDENCE, verdict=EvidenceVerdict.ACCEPTED) == 0
    assert seen(MetricName.WITNESS_EVIDENCE, verdict=verdict) == 1  # examined, and turned down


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

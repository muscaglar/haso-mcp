"""The order of the checks: a refusal can never name what the caller could not already see.

Size is checked first and scope second, so `never_tier` is only ever answered for targets INSIDE
the caller's scopes, and it names only the ids the caller had written out itself. What size-first
does tell a caller is that its selector matched more than 12 entities; the test of that order is
the one to change if the owner ever wants scope judged first.
"""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.clients import Client
from haso_house.domain.decisions import EntityAction
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import Evidence
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import PolicyLayer
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import Elm, kitchen_node, lounge_node
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    button_press,
    more_kitchen_lights,
    propose,
    refused,
    routine,
)

K = ActionKind
BEDROOM_LAMP = "light.bedroom_lamp"
"""Outside both of the kitchen node's scopes (kitchen; hallway and lounge with a witness)."""


def test_more_than_twelve_targets_is_refused_and_nothing_is_trimmed() -> None:
    spots = more_kitchen_lights(10)
    bench = Bench.build(extra=spots)
    thirteen = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in spots))

    decision = refused(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, *thirteen))))

    assert decision.reason is ReasonCode.TOO_MANY_TARGETS
    assert (decision.tier, decision.blocked) == (None, ())


def test_size_is_checked_before_scope_and_before_the_never_list() -> None:
    spots = more_kitchen_lights(8)
    bench = Bench.build(extra=spots)
    targets = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in spots), BEDROOM_LAMP, Elm.front_door)
    work = bench.act(K.TURN_ON, *targets, named=True)

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert len(targets) == 13
    assert (decision.reason, decision.blocked) == (ReasonCode.TOO_MANY_TARGETS, ())
    # The lock among them is still worth an alert, although the refusal does not mention it.
    (blocked,) = bench.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)
    assert blocked.fields == {"rule_id": "builtin.lock", "entity_count": 1}
    assert bench.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.ENGINE) == 1


def test_one_target_outside_both_scopes_refuses_the_whole_request_as_out_of_scope() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.kitchen_ceiling, BEDROOM_LAMP, named=True)

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE
    assert (decision.tier, decision.blocked) == (None, ())


def test_an_out_of_scope_never_entity_is_out_of_scope_names_nothing_and_is_still_logged() -> None:
    # The server rack is in the study, which the kitchen node cannot reach at all, AND it is on
    # the NEVER list. Answering `never_tier` would tell the caller that it exists.
    bench = Bench.build()
    work = bench.act(K.TURN_OFF, Elm.server_rack, named=True)

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE
    assert (decision.tier, decision.blocked) == (None, ())
    (blocked,) = bench.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)
    assert blocked.fields == {"rule_id": "builtin.critical_power", "entity_count": 1}
    assert bench.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.ENGINE) == 1


def test_scope_is_checked_before_the_never_list_across_the_targets_of_one_request() -> None:
    # The front-door lock IS inside the kitchen node's witness scope (the hallway); the bedroom
    # lamp is not. The answer must not depend on which of the two the engine looks at first.
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.front_door, BEDROOM_LAMP, named=True)

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert (decision.reason, decision.blocked) == (ReasonCode.OUT_OF_SCOPE, ())


def test_a_target_the_snapshot_does_not_hold_is_out_of_scope() -> None:
    bench = Bench.build()
    ghost = make_entity("light.kitchen_ghost", area="kitchen", platform="hue")
    work = EntityAction(K.TURN_ON, (ghost,), named_ids=frozenset({ghost.entity_id}))

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE


def test_no_target_at_all_is_out_of_scope() -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(propose(kitchen_node(), EntityAction(K.TURN_ON, ()))))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE


def test_never_tier_names_only_the_ids_the_caller_wrote_out_itself() -> None:
    bench = Bench.build()
    client = kitchen_node()
    targets = (Elm.front_door, Elm.door_release, Elm.hallway_ceiling)
    named = bench.act(K.TURN_ON, *targets, named=True)
    described = bench.act(K.TURN_ON, *targets)
    partly = EntityAction(K.TURN_ON, named.entities, named_ids=frozenset({Elm.front_door}))

    by_name = refused(bench.evaluate(propose(client, named)))
    by_description = refused(bench.evaluate(propose(client, described)))
    mixed = refused(bench.evaluate(propose(client, partly)))

    assert by_name.reason is by_description.reason is mixed.reason is ReasonCode.NEVER_TIER
    assert by_name.tier is by_description.tier is Tier.NEVER
    assert by_name.blocked == (Elm.door_release, Elm.front_door)
    assert by_description.blocked == ()
    assert mixed.blocked == (Elm.front_door,)


def test_the_fast_path_never_has_a_never_target_named_back_to_it() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.front_door)

    decision = refused(
        bench.evaluate(propose(kitchen_node(), work, tool=EntryPoint.HANDLE_UTTERANCE))
    )

    assert (decision.reason, decision.blocked) == (ReasonCode.NEVER_TIER, ())


def test_an_id_the_caller_named_is_not_named_back_unless_it_is_a_never_target() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.front_door, Elm.hallway_ceiling, named=True)

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert decision.blocked == (Elm.front_door,)


def test_every_never_rule_a_request_touches_is_logged_once_with_a_count_and_no_entity_id() -> None:
    chime = make_entity("button.kitchen_chime", area="kitchen")
    bell = make_entity("button.kitchen_bell", area="kitchen")
    bench = Bench.build(extra=[chime, bell])
    work = bench.act(K.TURN_ON, chime.entity_id, bell.entity_id, Elm.front_door)

    bench.evaluate(propose(kitchen_node(), work))

    logged = [event.fields for event in bench.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)]
    assert logged == [
        {"rule_id": "builtin.button", "entity_count": 2},
        {"rule_id": "builtin.lock", "entity_count": 1},
    ]
    assert bench.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.ENGINE) == 2


def test_an_unsupported_pair_is_refused_after_scope_and_the_never_list() -> None:
    bench = Bench.build()
    client = kitchen_node()
    sensor = bench.act(K.TURN_ON, Elm.kitchen_temperature)
    with_lock = bench.act(K.TURN_ON, Elm.kitchen_temperature, Elm.front_door)
    with_stranger = bench.act(K.TURN_ON, Elm.kitchen_temperature, BEDROOM_LAMP)

    assert refused(bench.evaluate(propose(client, sensor))).reason is ReasonCode.UNSUPPORTED_ACTION
    assert refused(bench.evaluate(propose(client, with_lock))).reason is ReasonCode.NEVER_TIER
    assert refused(bench.evaluate(propose(client, with_stranger))).reason is ReasonCode.OUT_OF_SCOPE


@pytest.mark.parametrize(
    ("client", "tainted", "proof", "answer"),
    [
        # lounge-node has no witness pin, and a press of the lounge node's is not the kitchen's.
        pytest.param(lounge_node(), True, None, ReasonCode.TAINTED_SESSION, id="taint, no pin"),
        pytest.param(
            kitchen_node(),
            True,
            button_press("lounge-node"),
            ReasonCode.TAINTED_SESSION,
            id="taint, a wrong proof",
        ),
        pytest.param(
            lounge_node(),
            False,
            button_press("kitchen-node"),
            ReasonCode.WITNESS_UNAVAILABLE,
            id="no pin, a wrong proof",
        ),
    ],
)
def test_taint_is_answered_before_a_missing_pin_and_a_missing_pin_before_a_wrong_proof(
    client: Client, tainted: bool, proof: Evidence | None, answer: ReasonCode
) -> None:
    # A tainted session learns nothing about pins or proofs, and a client with no pin learns
    # nothing about a proof: each earlier refusal keeps its reason.
    bench = Bench.build()
    proposal = propose(client, routine("welcome_home"), session_tainted=tainted)

    decision = refused(bench.evaluate(proposal, proof))

    assert (decision.reason, decision.tier) == (answer, Tier.WITNESS)

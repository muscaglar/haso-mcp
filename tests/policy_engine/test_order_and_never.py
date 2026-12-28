"""Size, scope and the NEVER list, in that order: what a refusal may name, and what stays shut."""

from __future__ import annotations

import pytest

from haso_house.domain import (
    BUILT_IN_NEVER,
    ActionKind,
    Client,
    EntityAction,
    EntityId,
    EntryPoint,
    Evidence,
    HouseService,
    PolicyDocument,
    ReasonCode,
    Tier,
)
from haso_house.ports import LogEvent, LogLevel, MetricName, PolicyLayer
from haso_house.testing import Elm, kitchen_node, lounge_node, make_entity, voice_client
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    asked,
    button_press,
    more_kitchen_lights,
    propose,
    refused,
    routine,
)

# ------------------------------------------------------------------------------------------------
# The order of the checks: a refusal can never name what the caller could not already see.
#
# Scope is checked first and size second, so no answer depends on anything outside the caller's
# scopes: counted first, a group of twelve lights and one more id would say whether that id exists.
# `never_tier` is only ever answered for targets INSIDE the scopes, and it names only the ids the
# caller had written out itself.
# ------------------------------------------------------------------------------------------------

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


def test_scope_is_checked_before_size() -> None:
    spots = more_kitchen_lights(9)
    bench = Bench.build(extra=spots)
    targets = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in spots), BEDROOM_LAMP)
    work = bench.act(K.TURN_ON, *targets, named=True)

    decision = refused(bench.evaluate(propose(kitchen_node(), work)))

    assert len(targets) == 13
    assert (decision.reason, decision.blocked) == (ReasonCode.OUT_OF_SCOPE, ())


def test_size_is_checked_before_the_never_list() -> None:
    spots = more_kitchen_lights(9)
    bench = Bench.build(extra=spots)
    targets = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in spots), Elm.front_door)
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
    # The log is the owner's. `/metrics` answers anyone, and would say that it exists, and is NEVER.
    assert bench.telemetry.total(MetricName.NEVER_BLOCKS) == 0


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


HALLWAY_NODE = voice_client("hallway-node", area="hallway")
THREE_IN_THE_HALLWAY = (Elm.front_door, Elm.door_release, Elm.hallway_ceiling)
type _Ids = tuple[str, ...]
NAMED_BACK: dict[str, tuple[Client, EntryPoint, _Ids, _Ids, _Ids]] = {
    # client, tool, targets, the ids the caller wrote out itself -> `blocked`
    "every id written out": (
        kitchen_node(),
        EntryPoint.ACT,
        THREE_IN_THE_HALLWAY,
        THREE_IN_THE_HALLWAY,
        (Elm.door_release, Elm.front_door),  # never the hallway ceiling: it is no NEVER target
    ),
    "one id written out": (
        kitchen_node(),
        EntryPoint.ACT,
        THREE_IN_THE_HALLWAY,
        (Elm.front_door,),
        (Elm.front_door,),
    ),
    "targets that were described": (kitchen_node(), EntryPoint.ACT, THREE_IN_THE_HALLWAY, (), ()),
    # The planner of the fast path never names an id; this is what the engine makes of that.
    "the fast path": (kitchen_node(), EntryPoint.HANDLE_UTTERANCE, (Elm.front_door,), (), ()),
    "one NEVER target among the lights of the caller's own room": (
        HALLWAY_NODE,
        EntryPoint.ACT,
        (Elm.hallway_ceiling, Elm.door_release, "light.hallway_porch"),
        (),
        (),
    ),
}


@pytest.mark.parametrize("case", NAMED_BACK)
def test_one_never_target_refuses_the_whole_request_and_names_only_ids_the_caller_wrote(
    case: str,
) -> None:
    client, tool, targets, written_out, blocked = NAMED_BACK[case]
    bench = Bench.build()
    named = frozenset(EntityId(entity_id) for entity_id in written_out)
    work = EntityAction(K.TURN_ON, bench.entities(*targets), named_ids=named)

    decision = refused(bench.evaluate(propose(client, work, tool=tool)))

    assert (decision.reason, decision.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert decision.blocked == blocked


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


# ------------------------------------------------------------------------------------------------
# FAIL CLOSED: the NEVER list refuses for every client, inside its scope too.
#
# Every entity below sits INSIDE the asking client's key-alone scope, so nothing but the NEVER step
# stands between the request and the house. Remove that step from the engine and these go red.
# ------------------------------------------------------------------------------------------------

IN_THE_KITCHEN = {
    "builtin.lock": (make_entity("lock.kitchen_door", area="kitchen"), K.TURN_ON),
    "builtin.alarm_panel": (make_entity("alarm_control_panel.kitchen", area="kitchen"), K.TURN_ON),
    "builtin.entry_cover": (
        make_entity("cover.kitchen_gate", area="kitchen", device_class="gate"),
        K.OPEN,
    ),
    "builtin.camera": (make_entity("camera.kitchen", area="kitchen"), K.TURN_ON),
    "builtin.device_tracker": (
        make_entity("device_tracker.kitchen_tag", area="kitchen"),
        K.TURN_ON,
    ),
    "builtin.person": (make_entity("person.cook", area="kitchen"), K.TURN_ON),
    "builtin.siren": (make_entity("siren.kitchen", area="kitchen"), K.TURN_ON),
    "builtin.valve": (make_entity("valve.kitchen_tap", area="kitchen"), K.OPEN),
    "builtin.button": (make_entity("button.kitchen_chime", area="kitchen"), K.TURN_ON),
    "builtin.automation": (make_entity("automation.kitchen_lights", area="kitchen"), K.TURN_ON),
    "builtin.update": (make_entity("update.kitchen_firmware", area="kitchen"), K.TURN_ON),
    # An ACTUATABLE domain on purpose: without the NEVER step this one would simply be switched.
    "builtin.critical_power": (
        make_entity("light.kitchen_fridge_feed", area="kitchen", labels=["critical_power"]),
        K.TURN_OFF,
    ),
}
"""One entity per built-in rule, furnished into the asking client's OWN room."""


def test_the_table_above_covers_every_built_in_rule() -> None:
    assert set(IN_THE_KITCHEN) == {rule.rule_id for rule in BUILT_IN_NEVER}


@pytest.mark.parametrize("rule_id", sorted(IN_THE_KITCHEN))
def test_never_tier_is_refused_even_when_client_scope_allows_it(rule_id: str) -> None:
    entity, kind = IN_THE_KITCHEN[rule_id]
    bench = Bench.build(extra=[entity])
    proposal = propose(kitchen_node(), bench.act(kind, entity.entity_id, named=True))

    decision = refused(bench.evaluate(proposal))

    assert decision.reason is ReasonCode.NEVER_TIER
    assert decision.tier is Tier.NEVER
    assert decision.blocked == (entity.entity_id,)
    (blocked,) = bench.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)
    assert blocked.level is LogLevel.WARNING
    assert blocked.fields == {"rule_id": rule_id, "entity_count": 1}
    assert bench.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.ENGINE) == 1


def test_the_policy_pin_is_all_that_keeps_the_door_release_shut() -> None:
    # The intercom exposes its door release as a LIGHT, in the hallway node's own room.
    pinned, unpinned = Bench.build(), Bench.build(PolicyDocument(serial=1))
    work = pinned.act(K.TURN_ON, Elm.door_release, named=True)

    decision = refused(pinned.evaluate(propose(HALLWAY_NODE, work)))
    without_the_pin = approved(unpinned.evaluate(propose(HALLWAY_NODE, work)))

    assert (decision.reason, decision.blocked) == (ReasonCode.NEVER_TIER, (Elm.door_release,))
    assert pinned.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)[0].fields == {
        "rule_id": "elm.door_release",
        "entity_count": 1,
    }
    # Which is exactly why the pin has to exist: no built-in rule can know this light.
    assert [call.service for call in without_the_pin.action.calls] == [HouseService.LIGHT_TURN_ON]


def test_a_cover_without_a_device_class_is_treated_as_a_way_into_the_house() -> None:
    hatch = make_entity("cover.kitchen_hatch", area="kitchen")
    blind = make_entity("cover.kitchen_blind", area="kitchen", device_class="blind")
    bench = Bench.build(extra=[hatch, blind])

    unclassified = bench.evaluate(propose(kitchen_node(), bench.act(K.OPEN, hatch.entity_id)))
    classified = bench.evaluate(propose(kitchen_node(), bench.act(K.OPEN, blind.entity_id)))

    assert refused(unclassified).reason is ReasonCode.NEVER_TIER
    assert asked(classified).tier is Tier.WITNESS  # a blind is no way in: a witness opens it


def test_naming_a_never_entity_in_the_shared_set_does_not_open_it() -> None:
    lock = make_entity("lock.kitchen_door", area="study", platform="zha")
    trusting = voice_client("kitchen-node", area="kitchen", shared=[lock.ref])
    bench = Bench.build(extra=[lock])

    decision = refused(bench.evaluate(propose(trusting, bench.act(K.TURN_ON, lock.entity_id))))

    assert decision.reason is ReasonCode.NEVER_TIER

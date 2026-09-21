"""FAIL CLOSED: the NEVER list refuses for every client, inside its scope too.

Every entity below sits INSIDE the asking client's key-alone scope, so nothing but the NEVER step
stands between the request and the house. Remove that step from the engine and these go red.
"""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.never import BUILT_IN_NEVER
from haso_house.domain.policy_rules import PolicyDocument
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import PolicyLayer
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import make_entity, voice_client
from haso_house.testing.elm_cottage import Elm, kitchen_node
from tests.policy_engine.bench import Bench, approved, asked, propose, refused

K = ActionKind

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
    hallway_node = voice_client("hallway-node", area="hallway")
    pinned, unpinned = Bench.build(), Bench.build(PolicyDocument(serial=1))
    work = pinned.act(K.TURN_ON, Elm.door_release, named=True)

    decision = refused(pinned.evaluate(propose(hallway_node, work)))
    without_the_pin = approved(unpinned.evaluate(propose(hallway_node, work)))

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


def test_one_never_target_refuses_the_whole_request_and_nothing_is_trimmed() -> None:
    bench = Bench.build()
    hallway_node = voice_client("hallway-node", area="hallway")
    work = bench.act(K.TURN_ON, Elm.hallway_ceiling, Elm.door_release, "light.hallway_porch")

    decision = refused(bench.evaluate(propose(hallway_node, work)))

    assert decision.reason is ReasonCode.NEVER_TIER

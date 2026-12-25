"""The NEVER list fails closed: each rule is pinned by a test that names what it protects."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import Entity, InvalidValueError, NeverRule, NeverRules
from haso_house.testing import elm_policy, make_entity

RULES = NeverRules.with_additions(elm_policy().never)


@pytest.mark.parametrize(
    ("entity", "rule_id"),
    [
        (make_entity("lock.front_door"), "builtin.lock"),
        (make_entity("alarm_control_panel.house"), "builtin.alarm_panel"),
        (make_entity("cover.garage_door", device_class="garage"), "builtin.entry_cover"),
        (make_entity("cover.side_gate", device_class="gate"), "builtin.entry_cover"),
        (make_entity("cover.back_door", device_class="door"), "builtin.entry_cover"),
        # The device class comes from a state attribute or an owner override and can be missing:
        # a garage door that lost it must not become a cover that one button press opens.
        (make_entity("cover.garage_door"), "builtin.entry_cover"),
        (make_entity("camera.driveway"), "builtin.camera"),
        (make_entity("device_tracker.resident_phone"), "builtin.device_tracker"),
        (make_entity("person.resident"), "builtin.person"),
        (make_entity("siren.hallway"), "builtin.siren"),
        (make_entity("valve.water_main"), "builtin.valve"),
        (make_entity("button.doorbell_chime"), "builtin.button"),
        (make_entity("automation.morning"), "builtin.automation"),
        (make_entity("update.core"), "builtin.update"),
        (make_entity("switch.server_rack", labels=("critical_power",)), "builtin.critical_power"),
        (make_entity("light.rack_lamp", labels=("critical_power",)), "builtin.critical_power"),
    ],
)
def test_every_built_in_rule_matches_what_it_protects(entity: Entity, rule_id: str) -> None:
    matched = RULES.match(entity)

    assert matched is not None
    assert matched.rule_id == rule_id


@pytest.mark.parametrize(
    "criteria",
    [
        {},  # would match every entity
        {"unique_id": "elm-door-release", "domain": "light"},  # a unique id needs its platform
        {"domain": "cover", "unclassified": True},  # "no class" of WHICH classes?
    ],
    ids=["no criterion", "a unique id without its platform", "unclassified without classes"],
)
def test_a_rule_that_would_not_mean_what_its_author_thinks_is_refused(
    criteria: dict[str, Any],
) -> None:
    with pytest.raises(InvalidValueError):
        NeverRule("test.rule", **criteria)


PLUG = make_entity("switch.gate_release", platform="zwave", unique_id="elm-gate", device_class="x")
SHOWN = replace(make_entity("light.gate_release", platform="switch_as_x"), shows=PLUG)


@pytest.mark.parametrize(
    ("rule", "holds"),
    [
        (NeverRule("a pin", domain="switch", platform="zwave", unique_id="elm-gate"), True),
        (NeverRule("another pin", platform="zwave", unique_id="elm-porch"), False),
        (NeverRule("an integration", platform="zwave"), True),
        (NeverRule("a class of it", platform="zwave", device_classes=frozenset({"x"})), True),
        (NeverRule("another class", platform="zwave", device_classes=frozenset({"y"})), False),
        # About every switch there is: the owner made THIS one a light so that it can be asked for.
        (NeverRule("a kind of thing", domain="switch"), False),
        (NeverRule("a class of things", device_classes=frozenset({"x"})), False),
        (NeverRule("the light itself", platform="switch_as_x"), True),
    ],
    ids=lambda case: case.rule_id if isinstance(case, NeverRule) else str(case),
)
def test_what_never_says_of_one_switch_holds_for_the_light_it_is_shown_as(
    rule: NeverRule, holds: bool
) -> None:
    assert rule.matches(SHOWN) is holds

"""The NEVER list fails closed: each rule is pinned by a test that names what it protects."""

from __future__ import annotations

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

"""The NEVER list fails closed: each rule is pinned by a test that names what it protects."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    BUILT_IN_NEVER,
    Entity,
    EntityId,
    InvalidValueError,
    LabelId,
    NeverRule,
    NeverRules,
)
from haso_house.testing import DOOR_RELEASE, FakeClock, elm_cottage, elm_policy, make_entity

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
    "entity",
    [
        make_entity("light.kitchen_ceiling"),
        make_entity("cover.lounge_blind", device_class="blind"),
        make_entity("cover.garage_door", device_class="shade"),  # classified, and no way in
        make_entity("light.unclassified"),
        make_entity("switch.desk_fan"),
    ],
)
def test_ordinary_entities_are_not_on_the_list(entity: Entity) -> None:
    assert RULES.match(entity) is None


def test_a_pinned_entity_stays_never_after_the_owner_renames_it() -> None:
    release = make_entity(
        "light.front_door_release",
        platform=DOOR_RELEASE.platform,
        unique_id=DOOR_RELEASE.unique_id,
    )
    renamed = replace(release, entity_id=EntityId("light.totally_harmless"))

    matched = RULES.match(renamed)

    assert matched is not None
    assert matched.rule_id == "elm.door_release"


def test_only_the_pin_protects_the_door_release_so_removing_it_is_visible() -> None:
    # The release is a `light`: no built-in rule can know what it opens. This is the entity the
    # fail-closed tests of the engine and the facade use, because without the pin it WOULD run.
    release = make_entity(
        "light.front_door_release",
        platform=DOOR_RELEASE.platform,
        unique_id=DOOR_RELEASE.unique_id,
    )

    assert NeverRules.with_additions().match(release) is None
    assert RULES.match(release) is not None


def test_every_built_in_rule_protects_something_at_elm_cottage() -> None:
    house = elm_cottage(FakeClock())
    matched = {rule.rule_id for e in house.registries().entities if (rule := RULES.match(e))}

    assert matched == {rule.rule_id for rule in RULES.rules}


def test_a_policy_document_can_add_rules_but_the_built_in_ones_always_come_first() -> None:
    assert RULES.rules[: len(BUILT_IN_NEVER)] == BUILT_IN_NEVER
    assert RULES.rules[-1].rule_id == "elm.door_release"
    assert NeverRules.with_additions().rules == BUILT_IN_NEVER


def test_every_criterion_of_a_rule_must_hold() -> None:
    rule = NeverRule("test.rule", domain="cover", label=LabelId("street_side"))

    assert rule.matches(make_entity("cover.bay_window", labels=("street_side",)))
    assert not rule.matches(make_entity("cover.bay_window"))
    assert not rule.matches(make_entity("light.bay_window", labels=("street_side",)))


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

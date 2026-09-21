"""The NEVER list fails closed: each rule is pinned by a test that names what it protects."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId, LabelId
from haso_house.domain.never import (
    BUILT_IN_NEVER,
    CRITICAL_LABEL,
    NEVER_SERVICE_DOMAINS,
    NeverRule,
    NeverRules,
)
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import DOOR_RELEASE, elm_cottage, elm_policy
from haso_house.testing.fake_clock import FakeClock

RULES = NeverRules.with_additions(elm_policy().never)


@pytest.mark.parametrize(
    ("entity", "rule_id"),
    [
        (make_entity("lock.front_door"), "builtin.lock"),
        (make_entity("alarm_control_panel.house"), "builtin.alarm_panel"),
        (make_entity("cover.garage_door", device_class="garage"), "builtin.entry_cover"),
        (make_entity("cover.side_gate", device_class="gate"), "builtin.entry_cover"),
        (make_entity("cover.back_door", device_class="door"), "builtin.entry_cover"),
        (make_entity("cover.unclassified"), "builtin.entry_cover"),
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
        make_entity("light.unclassified"),
        make_entity("switch.desk_fan"),
    ],
)
def test_ordinary_entities_are_not_on_the_list(entity: Entity) -> None:
    assert RULES.match(entity) is None


def test_a_cover_without_a_device_class_fails_closed() -> None:
    # The device class comes from a state attribute or an owner override and can be missing; a
    # garage door that lost it must not become an ordinary cover that one button press opens.
    garage = make_entity("cover.garage_door")

    matched = RULES.match(garage)

    assert matched is not None
    assert matched.rule_id == "builtin.entry_cover"
    assert RULES.match(replace(garage, device_class="shade")) is None


def test_unclassified_means_nothing_without_device_classes() -> None:
    with pytest.raises(InvalidValueError):
        NeverRule("test.loose", domain="cover", unclassified=True)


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


def test_a_rule_with_no_criterion_would_match_everything_and_is_refused() -> None:
    with pytest.raises(InvalidValueError):
        NeverRule("test.empty")


def test_a_unique_id_means_nothing_without_its_platform() -> None:
    with pytest.raises(InvalidValueError):
        NeverRule("test.orphan", domain="light", unique_id="elm-door-release")


@pytest.mark.parametrize("domain", ["zha", "matter", "zwave_js", "mqtt"])
def test_pairing_and_raw_publishing_domains_can_never_be_emitted(domain: str) -> None:
    assert domain in NEVER_SERVICE_DOMAINS


def test_the_critical_label_is_the_documented_one() -> None:
    assert CRITICAL_LABEL == "critical_power"

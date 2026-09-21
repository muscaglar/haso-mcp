"""The policy.yaml parser: what a valid file becomes, and that a file can only add to NEVER."""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import cast

import pytest
import yaml

from haso_house.domain.actions import ActionKind
from haso_house.domain.entities import EntityRef
from haso_house.domain.ids import EntityId, LabelId
from haso_house.domain.never import BUILT_IN_NEVER, NeverRule, NeverRules
from haso_house.domain.policy_rules import NumericClamp, PolicyDocument, SoftConfirmPolicy
from haso_house.policy.document import PolicyDocumentError, parse_policy
from haso_house.testing.elm_cottage import DOOR_RELEASE, Elm, elm_policy, elm_snapshot
from haso_house.testing.fake_clock import FakeClock

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "elm_policy.yaml"
SNAPSHOT = elm_snapshot(FakeClock())
STUDY_HATCH = SNAPSHOT.entities[EntityId("cover.study_hatch")]
LOUNGE_BLIND = SNAPSHOT.entities[Elm.lounge_blind]
FRONT_DOOR = SNAPSHOT.entities[Elm.front_door]


def elm_policy_file() -> dict[str, object]:
    """The documented example file, as a YAML loader hands it over."""
    return cast("dict[str, object]", yaml.safe_load(FIXTURE.read_text(encoding="utf-8")))


def test_the_documented_example_file_parses_into_the_elm_cottage_policy() -> None:
    assert parse_policy(elm_policy_file()) == elm_policy()


def test_a_file_with_only_a_serial_is_the_empty_policy_with_the_documented_defaults() -> None:
    document = parse_policy({"serial": 1})

    assert document == PolicyDocument(serial=1)
    assert document.soft_confirm == SoftConfirmPolicy(True, True)
    assert document.challenge_ttl_s == 45.0


def test_any_mapping_will_do_not_only_a_dict() -> None:
    assert parse_policy(MappingProxyType(elm_policy_file())) == elm_policy()


def test_whole_numbers_in_the_file_become_the_floats_the_model_holds() -> None:
    document = parse_policy(elm_policy_file())

    numbers = [document.challenge_ttl_s, *(clamp.minimum for clamp in document.clamps)]
    assert [type(number) for number in numbers] == [float, float, float]


def test_every_criterion_of_a_never_rule_is_carried_over() -> None:
    rule = {
        "id": "elm.shutters",
        "domain": "cover",
        "device_classes": ["shutter", "awning"],
        "label": "street_side",
        "platform": "zha",
        "unique_id": "elm-shutter-1",
    }

    document = parse_policy({"serial": 2, "never": [rule]})

    assert document.never == (
        NeverRule(
            "elm.shutters",
            domain="cover",
            device_classes=frozenset({"shutter", "awning"}),
            label=LabelId("street_side"),
            platform="zha",
            unique_id="elm-shutter-1",
        ),
    )


def test_a_clamp_can_be_pinned_to_one_entity_and_need_not_have_a_stated_maximum() -> None:
    clamp = {
        "id": "elm.bedroom_heating",
        "action": "set_temperature",
        "min": 15.5,
        "max": 19,
        "entity": {"domain": "climate", "platform": "demo", "unique_id": "elm-bedroom-thermostat"},
    }

    document = parse_policy({"serial": 2, "clamps": [clamp]})

    assert document.clamps == (
        NumericClamp(
            "elm.bedroom_heating",
            ActionKind.SET_TEMPERATURE,
            15.5,
            19.0,
            stated_maximum=None,
            entity=EntityRef("climate", "demo", "elm-bedroom-thermostat"),
        ),
    )


def test_soft_confirmation_triggers_and_the_deadline_can_be_set() -> None:
    document = parse_policy(
        {"serial": 2, "soft_confirm": {"when_media_playing": False}, "challenge_ttl_s": 60}
    )

    assert document.soft_confirm == SoftConfirmPolicy(True, when_media_playing=False)
    assert document.challenge_ttl_s == 60.0


def test_a_routine_is_witness_tier_unless_the_file_says_key_alone() -> None:
    document = parse_policy(elm_policy_file())

    assert {routine.routine_id: routine.key_alone for routine in document.routines} == {
        "goodnight": True,
        "welcome_home": False,
    }


@pytest.mark.parametrize(
    "never_section",
    [
        pytest.param(None, id="no never section"),
        pytest.param([], id="an empty never section"),
        pytest.param(
            [{"id": "elm.door_release", "domain": "light", "platform": "intercom"}],
            id="additions",
        ),
        pytest.param(
            [{"id": "elm.locks", "domain": "lock", "platform": "no_such_platform"}],
            id="a narrower rule for a built-in domain",
        ),
    ],
)
def test_no_policy_file_can_shorten_the_never_list(never_section: list[object] | None) -> None:
    file: dict[str, object] = {"serial": 9}
    if never_section is not None:
        file["never"] = never_section

    rules = NeverRules.with_additions(parse_policy(file).never)

    assert rules.rules[: len(BUILT_IN_NEVER)] == BUILT_IN_NEVER
    front_door, hatch = rules.match(FRONT_DOOR), rules.match(STUDY_HATCH)
    assert front_door is not None
    assert front_door.rule_id == "builtin.lock"
    assert STUDY_HATCH.device_class is None
    assert hatch is not None
    assert hatch.rule_id == "builtin.entry_cover"
    assert rules.match(LOUNGE_BLIND) is None


@pytest.mark.parametrize(
    "file",
    [
        {"serial": 9, "never_remove": ["builtin.lock"]},
        {"serial": 9, "allow": [{"domain": "lock"}]},
        {"serial": 9, "never": [{"id": "builtin.lock", "domain": "lock", "platform": "nothing"}]},
        {"serial": 9, "never": [{"id": "elm.covers", "domain": "cover", "unclassified": False}]},
        {"serial": 9, "never": [{"id": "elm.locks", "domain": "lock", "enabled": False}]},
    ],
    ids=["a removal key", "an allow key", "a built-in id", "unclassified", "a disabled rule"],
)
def test_a_file_that_tries_to_weaken_a_built_in_rule_is_refused_as_a_whole(
    file: dict[str, object],
) -> None:
    with pytest.raises(PolicyDocumentError):
        parse_policy(file)


def test_the_policys_own_never_pin_is_what_blocks_the_door_release() -> None:
    door_release = SNAPSHOT.entities[Elm.door_release]
    assert door_release.ref == DOOR_RELEASE

    with_pin = NeverRules.with_additions(parse_policy(elm_policy_file()).never)
    without_pin = NeverRules.with_additions(parse_policy({"serial": 7}).never)

    matched = with_pin.match(door_release)
    assert matched is not None
    assert matched.rule_id == "elm.door_release"
    assert without_pin.match(door_release) is None

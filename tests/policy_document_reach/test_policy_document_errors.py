"""Every way policy.yaml can be wrong in its structure: refused, with the path, quoting nothing.

Each case starts from one valid file and breaks exactly one thing (see `policy_files`). Unknown
keys, the alphabet of names and ids, and clamps have test modules of their own.
"""

from __future__ import annotations

import copy

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.policy import document
from haso_house.policy.document import parse_policy
from tests.policy_document_reach.policy_files import (
    REMOVED,
    SECRET,
    broken,
    refusal_of,
    valid_file,
)

REF = {"domain": "light", "platform": "hue", "unique_id": SECRET}
TEXT = "must be text (quote it if it looks like a number)"


def test_the_file_every_case_starts_from_is_valid() -> None:
    assert parse_policy(valid_file()).serial == 4


CASES = [
    # a never rule must say what it matches
    pytest.param(
        ("never", 0),
        {"id": "elm.nothing"},
        "never[0]",
        "needs a domain, device_classes, a label or a platform",
        id="never rule without any criterion",
    ),
    pytest.param(
        ("never", 0),
        {"id": "elm.pin", "domain": "light", "unique_id": SECRET},
        "never[0].unique_id",
        "needs `platform` beside it",
        id="unique_id without platform",
    ),
    # references are {domain, platform, unique_id}, all three
    pytest.param(
        ("routines", 0, "script", "domain"),
        REMOVED,
        "routines[0].script.domain",
        "is required",
        id="script reference without domain",
    ),
    pytest.param(
        ("audited_scenes", 0, "domain"),
        REMOVED,
        "audited_scenes[0].domain",
        "is required",
        id="scene reference without domain",
    ),
    pytest.param(
        ("clamps", 0, "entity", "domain"),
        REMOVED,
        "clamps[0].entity.domain",
        "is required",
        id="clamp entity without domain",
    ),
    pytest.param(
        ("clamps", 0, "entity", "platform"),
        REMOVED,
        "clamps[0].entity.platform",
        "is required",
        id="clamp entity without platform",
    ),
    pytest.param(
        ("routines", 0, "script", "domain"),
        "light",
        "routines[0].script.domain",
        "must be `script`",
        id="a routine that is not a script",
    ),
    pytest.param(
        ("audited_scenes", 1),
        REF,
        "audited_scenes[1].domain",
        "must be `scene`",
        id="an audited scene that is not a scene",
    ),
    # the deadline
    pytest.param(
        ("challenge_ttl_s",), 61, "challenge_ttl_s", "must be above 0 and at most 60", id="ttl>60"
    ),
    pytest.param(
        ("challenge_ttl_s",), 0, "challenge_ttl_s", "must be above 0 and at most 60", id="ttl 0"
    ),
    # repeated ids
    pytest.param(
        ("never", 1),
        {"id": "elm.pin", "domain": "cover"},
        "never[1].id",
        "repeats never[0].id",
        id="duplicate never id",
    ),
    pytest.param(
        ("clamps", 1),
        {"id": "elm.heating", "action": "set_volume", "min": 0, "max": 40},
        "clamps[1].id",
        "repeats clamps[0].id",
        id="duplicate clamp id",
    ),
    pytest.param(
        ("routines", 1),
        {"id": "goodnight", "script": {**REF, "domain": "script"}, "say": SECRET},
        "routines[1].id",
        "repeats routines[0].id",
        id="duplicate routine id",
    ),
    # types
    pytest.param(("serial",), REMOVED, "serial", "is required", id="no serial"),
    pytest.param(("serial",), "7", "serial", "must be a whole number", id="text serial"),
    pytest.param(("serial",), True, "serial", "must be a whole number", id="bool serial"),
    pytest.param(("serial",), 7.5, "serial", "must be a whole number", id="fractional serial"),
    pytest.param(("never",), None, "never", "must be a list", id="empty never section"),
    pytest.param(("clamps",), {"id": SECRET}, "clamps", "must be a list", id="clamps not a list"),
    pytest.param(("routines", 0), SECRET, "routines[0]", "must be a mapping", id="routine as text"),
    pytest.param(("soft_confirm",), [True], "soft_confirm", "must be a mapping", id="soft list"),
    pytest.param(
        ("routines", 0, "key_alone"),
        "yes",
        "routines[0].key_alone",
        "must be true or false",
        id="key_alone as text",
    ),
    pytest.param(("routines", 0, "say"), "", "routines[0].say", "must not be empty", id="no say"),
    pytest.param(("never", 0, "unique_id"), 12345, "never[0].unique_id", TEXT, id="numeric id"),
    pytest.param(
        ("never", 0, "device_classes"), SECRET, "never[0].device_classes", "must be a list", id="dc"
    ),
    pytest.param(
        ("never", 0, "device_classes"), ["garage", 3], "never[0].device_classes[1]", TEXT, id="dc3"
    ),
]


@pytest.mark.parametrize(("where", "value", "path", "problem"), CASES)
def test_a_broken_file_is_refused_with_its_path_and_none_of_its_content(
    where: tuple[str | int, ...], value: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(where, value))

    assert (error.path, error.problem) == (path, problem)


@pytest.mark.parametrize(
    ("where", "value", "path", "problem"),
    [
        pytest.param(
            ("routines", 0, "script"),
            "script.goodnight",
            "routines[0].script",
            "must be a mapping",
            id="a routine's script",
        ),
        pytest.param(
            ("routines", 0, "script"),
            {"entity_id": "script.goodnight"},
            "routines[0].script",
            "has a key this file does not know (it knows: domain, platform, unique_id)",
            id="a routine's script, as a key",
        ),
        pytest.param(
            ("audited_scenes", 0),
            "scene.kitchen_cooking",
            "audited_scenes[0]",
            "must be a mapping",
            id="an audited scene",
        ),
        pytest.param(
            ("clamps", 0, "entity"),
            "climate.lounge_thermostat",
            "clamps[0].entity",
            "must be a mapping",
            id="a clamp's entity",
        ),
        pytest.param(
            ("never", 0, "entity_id"),
            "light.front_door_release",
            "never[0]",
            "has a key this file does not know "
            "(it knows: id, domain, device_classes, label, platform, unique_id)",
            id="a never rule",
        ),
        pytest.param(
            ("never", 0, "domain"),
            "light.front_door_release",
            "never[0].domain",
            "must be a lower-case identifier of a-z 0-9 _ (not an entity id)",
            id="a never rule's domain",
        ),
    ],
)
def test_an_entity_id_is_never_accepted_where_a_reference_belongs(
    where: tuple[str | int, ...], value: object, path: str, problem: str
) -> None:
    # An entity id changes when the owner renames the entity; a rule keyed by one would then
    # silently stop applying.
    error = refusal_of(broken(where, value))

    assert (error.path, error.problem) == (path, problem)


@pytest.mark.parametrize("content", [None, [SECRET], SECRET, 7], ids=["empty", "list", "text", "7"])
def test_a_file_that_is_not_a_mapping_is_refused_at_the_root(content: object) -> None:
    assert str(refusal_of(content)) == "policy: must be a mapping"


def test_a_rule_the_domain_model_gains_later_is_still_refused_without_quoting_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: object) -> None:
        raise InvalidValueError(f"clamp {SECRET!r} breaks a rule nobody has written yet")

    monkeypatch.setattr(document, "NumericClamp", refuse)

    error = refusal_of(copy.deepcopy(valid_file()))

    assert str(error) == "policy: breaks a rule of the policy model"

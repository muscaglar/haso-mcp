"""A broken policy.yaml is refused with the path of the mistake and none of the file's content."""

from __future__ import annotations

import copy
from typing import cast

import pytest
import yaml

from haso_house.domain import BUILT_IN_NEVER, InvalidValueError
from haso_house.policy import document, parse_policy
from tests.policy_document_reach.policy_files import (
    REMOVED,
    SECRET,
    SECRET_KEY,
    broken,
    refusal_of,
    valid_file,
)

# ------------------------------------------------------------------------------------------------
# Every way policy.yaml can be wrong in its structure: refused, with the path, quoting nothing.
#
# Each case starts from one valid file and breaks exactly one thing (see `policy_files`). Unknown
# keys and the alphabet of names and ids follow below; clamps are in test_parse_policy.py.
# ------------------------------------------------------------------------------------------------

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


# ------------------------------------------------------------------------------------------------
# The file as an owner really types it: what YAML makes of a line before the parser sees it.
# ------------------------------------------------------------------------------------------------

ROUTINE = "id: goodnight\n  say: Good night.\n  script: "
SCRIPT = "{domain: script, platform: script, unique_id: elm-goodnight}"


@pytest.mark.parametrize(
    ("text", "path", "problem"),
    [
        pytest.param(
            "never:\n- {id: elm.pin, platform: intercom, unique_id: 0123}",
            "never[0].unique_id",
            TEXT,
            id="a unique id of digits is read as a number",
        ),
        pytest.param(
            "never:\n- {id: elm.pin, platform: intercom, unique_id: 12:30:00}",
            "never[0].unique_id",
            TEXT,
            id="a unique id with colons is read as sixty-based",
        ),
        pytest.param(
            f"routines:\n- id: goodnight\n  say: Off\n  script: {SCRIPT}",
            "routines[0].say",
            TEXT,
            id="a sentence that YAML reads as false",
        ),
        pytest.param(
            "clamps:\n- {id: elm.heating, action: set_temperature, min: 16, max: '21,5'}",
            "clamps[0].max",
            "must be a number",
            id="a decimal comma",
        ),
        pytest.param(
            f"routines:\n- {ROUTINE}script.goodnight",
            "routines[0].script",
            "must be a mapping",
            id="a script given by its entity id",
        ),
    ],
)
def test_what_yaml_makes_of_a_typed_line_is_refused_with_the_documented_phrase(
    text: str, path: str, problem: str
) -> None:
    error = refusal_of(yaml.safe_load(f"serial: 1\n{text}\n"))

    assert (error.path, error.problem) == (path, problem)


def test_an_empty_file_and_one_of_comments_only_are_refused_at_the_root() -> None:
    for text in ("", "# policy.yaml\n"):
        assert str(refusal_of(yaml.safe_load(text))) == "policy: must be a mapping"


# ------------------------------------------------------------------------------------------------
# An unknown key is refused, and never repeated: a key is the file's own words too.
#
# A slip of indentation or a flow mapping without its colon turns a unique id into a key, so a key
# is quoted no more than a value is. The error points at the SECTION and names the keys that
# section does know, which come from this project's schema and not from the file.
# ------------------------------------------------------------------------------------------------

UNKNOWN = "has a key this file does not know"
REF_KEYS = "domain, platform, unique_id"
SECTIONS = [
    pytest.param(
        (),
        "policy",
        "serial, never, clamps, routines, audited_scenes, soft_confirm, challenge_ttl_s, limits, "
        "weather",
        id="the file itself",
    ),
    pytest.param(
        ("never", 0), "never[0]", "id, domain, device_classes, label, platform, unique_id", id="n"
    ),
    pytest.param(("clamps", 0), "clamps[0]", "id, action, min, max, stated_max, entity", id="c"),
    pytest.param(("clamps", 0, "entity"), "clamps[0].entity", REF_KEYS, id="a clamp's entity"),
    pytest.param(("routines", 0), "routines[0]", "id, script, say, key_alone", id="a routine"),
    pytest.param(("routines", 0, "script"), "routines[0].script", REF_KEYS, id="a script"),
    pytest.param(("audited_scenes", 0), "audited_scenes[0]", REF_KEYS, id="an audited scene"),
    pytest.param(
        ("soft_confirm",), "soft_confirm", "when_no_wake_word, when_media_playing", id="soft"
    ),
    pytest.param(
        ("limits",),
        "limits",
        "key_alone_max_entities, witness_max_entities, many_without_witness",
        id="the caps",
    ),
    pytest.param(("weather",), "weather", "entity, timezone", id="the weather"),
    pytest.param(("weather", "entity"), "weather.entity", REF_KEYS, id="the weather entity"),
]


@pytest.mark.parametrize(("section", "path", "known"), SECTIONS)
def test_an_unknown_key_is_pointed_at_with_the_keys_its_section_knows(
    section: tuple[str | int, ...], path: str, known: str
) -> None:
    error = refusal_of(broken((*section, SECRET_KEY), 1))

    assert (error.path, error.problem) == (path, f"{UNKNOWN} (it knows: {known})")
    assert SECRET_KEY not in str(error)


@pytest.mark.parametrize(
    "key",
    # `{domain: light, platform: hue, a4c138f2b7}` is valid YAML: the unique id becomes a key.
    [SECRET, f"{SECRET} with spaces", "x" * 41, 17, "maxx", "a4c138f2b7"],
    ids=["dashes", "spaces", "long", "a number", "a misspelling", "a slipped unique id"],
)
def test_an_unknown_key_is_never_repeated_whatever_it_looks_like(key: str | int) -> None:
    # The section decides the path and the hint (above); the key's shape decides only which
    # validation code reports it, so one section is enough to show that none of them is quoted.
    error = refusal_of(broken(("clamps", 0, key), 1))

    assert (error.path, error.problem.partition(" (")[0]) == ("clamps[0]", UNKNOWN)
    assert str(key) not in str(error)


def test_the_name_a_key_has_inside_this_module_is_not_a_key_of_the_file() -> None:
    error = refusal_of(broken(("never", 0, "rule_id"), SECRET))

    assert (error.path, error.problem.partition(" (")[0]) == ("never[0]", UNKNOWN)


def test_a_misspelt_key_is_reported_before_the_key_it_left_missing() -> None:
    file = broken(("routines", 0, "script", "unique_id"), REMOVED)
    file["routines"][0]["script"]["uniqueid"] = SECRET

    error = refusal_of(file)

    assert (error.path, error.problem) == (
        "routines[0].script",
        f"{UNKNOWN} (it knows: {REF_KEYS})",
    )


def mappings_of(value: object, path: tuple[str | int, ...] = ()) -> list[tuple[str | int, ...]]:
    """Where every mapping of a file sits, the file itself included."""
    if isinstance(value, dict):
        nested = cast("dict[str, object]", value).items()
        return [path, *(found for key, held in nested for found in mappings_of(held, (*path, key)))]
    if isinstance(value, list):
        rows = enumerate(cast("list[object]", value))
        return [found for index, held in rows for found in mappings_of(held, (*path, index))]
    return []


def test_no_mapping_of_a_file_answers_an_unknown_key_without_saying_which_keys_it_knows() -> None:
    # The hint is what gets an owner past a misspelt key. A section added to the file format and
    # forgotten where the hints are kept would still refuse, and leave the owner guessing.
    sections = mappings_of(valid_file())

    assert len(sections) == len(SECTIONS), "the table above and the valid file cover the same"
    for section in sections:
        error = refusal_of(broken((*section, SECRET_KEY), 1))
        assert error.problem.startswith(f"{UNKNOWN} (it knows: "), error.path


# ------------------------------------------------------------------------------------------------
# The alphabet of names and ids: a criterion that could never match is refused, not loaded.
#
# Home Assistant writes domains, platforms, labels and device classes in lower-case `a-z 0-9 _`.
# A never rule for the domain `Light` would load, count as one rule in `policy.loaded`, and protect
# nothing. Ids are logged as telemetry tokens and printed in the reach list, so they are held to
# the alphabet of a token, and `builtin.` stays the name space of the built-in NEVER rules.
# ------------------------------------------------------------------------------------------------

NAME_RULE = "must be a lower-case identifier of a-z 0-9 _ (not an entity id)"
ID_RULE = "must be 1 to 64 of A-Z a-z 0-9 . _ + -"
RESERVED = "must not start with `builtin.`, which names built-in rules"


NAMES: list[tuple[tuple[str | int, ...], object, str]] = [
    (("never", 0, "domain"), "Light", "never[0].domain"),
    (("never", 0, "platform"), "Light", "never[0].platform"),
    (("never", 0, "label"), "Light", "never[0].label"),
    (("never", 0, "device_classes"), ["garage", "Door"], "never[0].device_classes[1]"),
    (("clamps", 0, "entity", "domain"), "Light", "clamps[0].entity.domain"),
    (("clamps", 0, "entity", "platform"), "Light", "clamps[0].entity.platform"),
    (("routines", 0, "script", "domain"), "Light", "routines[0].script.domain"),
    (("routines", 0, "script", "platform"), "Light", "routines[0].script.platform"),
    (("audited_scenes", 0, "domain"), "Light", "audited_scenes[0].domain"),
    (("audited_scenes", 0, "platform"), "Light", "audited_scenes[0].platform"),
]


@pytest.mark.parametrize(
    ("where", "value", "path"), [pytest.param(*row, id=row[2]) for row in NAMES]
)
def test_every_name_in_the_file_is_held_to_the_alphabet(
    where: tuple[str | int, ...], value: object, path: str
) -> None:
    error = refusal_of(broken(where, value))

    assert (error.path, error.problem) == (path, NAME_RULE)


@pytest.mark.parametrize(
    "name",
    ["  ", "light.front_door_release", "street side", "light\n", "garâge", "a-b"],
    ids=["blank", "an entity id", "a space", "a line break", "an accent", "a dash"],
)
def test_a_name_no_entity_could_carry_is_refused(name: str) -> None:
    error = refusal_of(broken(("never", 0, "domain"), name))

    assert (error.path, error.problem) == ("never[0].domain", NAME_RULE)


@pytest.mark.parametrize(
    "where",
    [("never", 0, "domain"), ("never", 0, "id"), ("clamps", 0, "id"), ("routines", 0, "id")],
    ids=["a name", "a never id", "a clamp id", "a routine id"],
)
def test_an_empty_name_or_id_is_called_empty(where: tuple[str | int, ...]) -> None:
    error = refusal_of(broken(where, ""))

    assert (error.path, error.problem) == (f"{where[0]}[0].{where[2]}", "must not be empty")


def test_a_unique_id_is_free_text_because_integrations_write_anything_there() -> None:
    file = broken(("never", 0, "unique_id"), "00:1A:2b / Relay #2 (left)")

    assert parse_policy(file).never[0].unique_id == "00:1A:2b / Relay #2 (left)"


@pytest.mark.parametrize("section", ["never", "clamps", "routines"])
def test_every_id_in_the_file_is_held_to_the_alphabet_of_a_token(section: str) -> None:
    error = refusal_of(broken((section, 0, "id"), "elm heating"))

    assert (error.path, error.problem) == (f"{section}[0].id", ID_RULE)


@pytest.mark.parametrize(
    "bad_id",
    ["x" * 65, "good\tnight", "elm.pin\n", "elm\x1b[2Jpin", "elm/pin", "küche"],
    ids=["too long", "a tab", "a line break", "an escape", "a slash", "an umlaut"],
)
def test_an_id_that_is_not_a_printable_token_is_refused(bad_id: str) -> None:
    error = refusal_of(broken(("routines", 0, "id"), bad_id))

    assert (error.path, error.problem) == ("routines[0].id", ID_RULE)


@pytest.mark.parametrize("section", ["never", "clamps", "routines"])
def test_an_id_may_use_the_whole_token_alphabet_up_to_64_characters(section: str) -> None:
    longest = "Elm.pin_2+b-" + "x" * 52
    assert len(longest) == 64

    parse_policy(broken((section, 0, "id"), longest))


@pytest.mark.parametrize(
    "rule_id",
    ["builtin.lock", "builtin.locks", "BuiltIn.lock", "builtin."],
    ids=["a built-in id", "a look-alike", "another case", "the bare prefix"],
)
def test_a_never_addition_cannot_take_a_name_that_reads_as_a_built_in_rule(rule_id: str) -> None:
    # An audit record naming `builtin.*` must always mean a rule no file can change.
    error = refusal_of(broken(("never", 0, "id"), rule_id))

    assert (error.path, error.problem) == ("never[0].id", RESERVED)


def test_every_built_in_rule_lives_in_the_reserved_name_space() -> None:
    # The parser reserves the prefix, not a list of ids: a built-in rule named otherwise
    # could be impersonated by a file.
    assert all(rule.rule_id.startswith("builtin.") for rule in BUILT_IN_NEVER)


def test_the_reserved_prefix_is_about_never_rules_only() -> None:
    file = valid_file()
    file["clamps"][0]["id"] = "builtin.heating"
    file["never"][0]["id"] = "elm.builtin.lock"

    document = parse_policy(file)

    assert document.clamps[0].clamp_id == "builtin.heating"
    assert document.never[0].rule_id == "elm.builtin.lock"

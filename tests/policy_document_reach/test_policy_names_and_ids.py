"""The alphabet of names and ids: a criterion that could never match is refused, not loaded.

Home Assistant writes domains, platforms, labels and device classes in lower-case `a-z 0-9 _`.
A never rule for the domain `Light` would load, count as one rule in `policy.loaded`, and protect
nothing. Ids are logged as telemetry tokens and printed in the reach list, so they are held to
the alphabet of a token, and `builtin.` stays the name space of the built-in NEVER rules.
"""

from __future__ import annotations

import pytest

from haso_house.domain.never import BUILT_IN_NEVER
from haso_house.policy.document import parse_policy
from tests.policy_document_reach.policy_files import broken, refusal_of, valid_file

NAME_RULE = "must be a lower-case identifier of a-z 0-9 _ (not an entity id)"
ID_RULE = "must be 1 to 64 of A-Z a-z 0-9 . _ + -"
RESERVED = "must not start with `builtin.`, which names built-in rules"


NAMES: list[tuple[tuple[str | int, ...], str]] = [
    (("never", 0, "domain"), "never[0].domain"),
    (("never", 0, "platform"), "never[0].platform"),
    (("never", 0, "label"), "never[0].label"),
    (("clamps", 0, "entity", "domain"), "clamps[0].entity.domain"),
    (("clamps", 0, "entity", "platform"), "clamps[0].entity.platform"),
    (("routines", 0, "script", "domain"), "routines[0].script.domain"),
    (("routines", 0, "script", "platform"), "routines[0].script.platform"),
    (("audited_scenes", 0, "domain"), "audited_scenes[0].domain"),
    (("audited_scenes", 0, "platform"), "audited_scenes[0].platform"),
]


@pytest.mark.parametrize(
    ("where", "path"), [pytest.param(where, path, id=path) for where, path in NAMES]
)
@pytest.mark.parametrize(
    "name",
    ["Light", "  ", "light.front_door_release", "street side", "light\n", "garâge", "a-b"],
    ids=["capital", "blank", "an entity id", "a space", "a line break", "an accent", "a dash"],
)
def test_a_name_no_entity_could_carry_is_refused(
    where: tuple[str | int, ...], path: str, name: str
) -> None:
    error = refusal_of(broken(where, name))

    assert (error.path, error.problem) == (path, NAME_RULE)


def test_each_device_class_is_held_to_the_same_alphabet() -> None:
    error = refusal_of(broken(("never", 0, "device_classes"), ["garage", "Door"]))

    assert (error.path, error.problem) == ("never[0].device_classes[1]", NAME_RULE)


def test_an_empty_name_is_called_empty() -> None:
    error = refusal_of(broken(("never", 0, "domain"), ""))

    assert (error.path, error.problem) == ("never[0].domain", "must not be empty")


def test_a_unique_id_is_free_text_because_integrations_write_anything_there() -> None:
    file = broken(("never", 0, "unique_id"), "00:1A:2b / Relay #2 (left)")

    assert parse_policy(file).never[0].unique_id == "00:1A:2b / Relay #2 (left)"


@pytest.mark.parametrize("section", ["never", "clamps", "routines"])
@pytest.mark.parametrize(
    "bad_id",
    ["x" * 65, "elm heating", "good\tnight", "elm.pin\n", "elm\x1b[2Jpin", "elm/pin", "küche"],
    ids=["too long", "a space", "a tab", "a line break", "an escape", "a slash", "an umlaut"],
)
def test_an_id_that_is_not_a_printable_token_is_refused(section: str, bad_id: str) -> None:
    error = refusal_of(broken((section, 0, "id"), bad_id))

    assert (error.path, error.problem) == (f"{section}[0].id", ID_RULE)


@pytest.mark.parametrize("section", ["never", "clamps", "routines"])
def test_an_id_may_use_the_whole_token_alphabet_up_to_64_characters(section: str) -> None:
    longest = "Elm.pin_2+b-" + "x" * 52
    assert len(longest) == 64

    parse_policy(broken((section, 0, "id"), longest))


@pytest.mark.parametrize("section", ["never", "clamps", "routines"])
def test_an_empty_id_is_called_empty(section: str) -> None:
    error = refusal_of(broken((section, 0, "id"), ""))

    assert (error.path, error.problem) == (f"{section}[0].id", "must not be empty")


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

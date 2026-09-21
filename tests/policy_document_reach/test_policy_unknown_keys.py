"""An unknown key is refused, and never repeated: a key is the file's own words too.

A slip of indentation or a flow mapping without its colon turns a unique id into a key, so a key
is quoted no more than a value is. The error points at the SECTION and names the keys that
section does know, which come from this project's schema and not from the file.
"""

from __future__ import annotations

import pytest

from haso_house.policy import document
from tests.policy_document_reach.policy_files import (
    REMOVED,
    SECRET,
    SECRET_KEY,
    broken,
    refusal_of,
    valid_file,
)

UNKNOWN = "has a key this file does not know"
REF_KEYS = "domain, platform, unique_id"
SECTIONS = [
    pytest.param(
        (),
        "policy",
        "serial, never, clamps, routines, audited_scenes, soft_confirm, challenge_ttl_s",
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
]


@pytest.mark.parametrize(("section", "path", "known"), SECTIONS)
@pytest.mark.parametrize(
    "key",
    [SECRET_KEY, SECRET, f"{SECRET} with spaces", "x" * 41, 17, "maxx"],
    ids=["shaped like a key", "dashes", "spaces", "long", "a number", "a misspelling"],
)
def test_an_unknown_key_is_pointed_at_and_never_repeated_whatever_it_looks_like(
    section: tuple[str | int, ...], path: str, known: str, key: str | int
) -> None:
    error = refusal_of(broken((*section, key), 1))

    assert (error.path, error.problem) == (path, f"{UNKNOWN} (it knows: {known})")
    assert str(key) not in str(error).replace(known, "")


def test_a_unique_id_that_slipped_into_key_position_is_not_printed() -> None:
    # `{domain: light, platform: hue, a4c138f2b7}` is valid YAML: the id becomes a key.
    file = valid_file()
    file["never"][0] = {"id": "elm.pin", "domain": "light", "platform": "hue", "a4c138f2b7": None}

    error = refusal_of(file)

    assert error.path == "never[0]"
    assert "a4c138f2b7" not in str(error)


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


def test_a_section_the_key_table_forgot_is_still_refused_only_without_its_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The table of sections is kept by hand. Forgetting a line must cost the hint, never the
    # refusal and never a crash.
    monkeypatch.setattr(document, "_SECTIONS", {})

    error = refusal_of(broken(("clamps", 0, SECRET_KEY), 1))

    assert str(error) == f"clamps[0]: {UNKNOWN}"

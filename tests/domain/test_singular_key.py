"""`singular_key` and `singular_sentence`: English plurals made singular, the same on both sides
of a comparison, so that a name said in the plural meets the name as written; and `areas_called`."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haso_house.domain import (
    Area,
    AreaId,
    HaConnectionId,
    HouseSnapshot,
    folded,
    singular_key,
    singular_sentence,
)
from haso_house.testing import ELM_EPOCH

_STEMS = st.text(alphabet="abcdfghjklmnopqrtvwy", min_size=3, max_size=10)
"""Words with no "s", "e", "i" or "u", so that an "s" added to one makes no other ending."""


@pytest.mark.parametrize(
    ("plural", "singular"),
    [
        ("lounge lamps", "lounge lamp"),
        ("batteries", "battery"),
        ("glasses", "glass"),
        ("dishes", "dish"),
        ("switches", "switch"),
        ("boxes", "box"),
        ("lounge blinds", "lounge blind"),
        ("lamps", "lamp"),
    ],
)
def test_the_plural_and_the_singular_meet(plural: str, singular: str) -> None:
    assert singular_key(plural) == singular_key(singular) == singular


@pytest.mark.parametrize(
    "word",
    ["status", "glass", "axis", "what's", "lee's", "tv2", "bus", "gas", "his", "tv"],
)
def test_some_words_stay_as_they_are(word: str) -> None:
    assert singular_key(word) == word


@given(st.text())
def test_the_key_is_never_longer_and_making_it_again_changes_nothing(text: str) -> None:
    key = singular_key(folded(text))

    assert len(key) <= len(folded(text))
    assert singular_key(key) == key


@given(_STEMS)
def test_a_word_and_its_regular_plural_meet(stem: str) -> None:
    assert singular_key(stem + "s") == singular_key(stem)


@given(_STEMS, st.sampled_from(["ss", "sh", "ch", "x", "z"]))
def test_a_word_that_ends_in_a_hiss_and_its_plural_in_es_meet(stem: str, hiss: str) -> None:
    word = stem + hiss

    assert singular_key(word + "es") == singular_key(word)


@given(st.text(alphabet="abcdefghjklmnpqrtvwxz", min_size=3, max_size=10))
def test_a_word_in_y_and_its_plural_in_ies_meet(stem: str) -> None:
    assert singular_key(stem + "ies") == singular_key(stem + "y") == stem + "y"


@given(st.text())
def test_a_sentence_is_never_longer_and_making_it_again_changes_nothing(text: str) -> None:
    singular = singular_sentence(text)

    assert len(singular) <= len(text)
    assert singular_sentence(singular) == singular


@pytest.mark.parametrize(
    ("said", "asked"),
    [
        ("Turn off the Lounge Lamps!", "Turn off the Lounge Lamp!"),
        ("  turn OFF  the LIGHTS,\tplease ", "  turn OFF  the LIGHT,\tplease "),
        ("open the BATTERIES' boxes", "open the BATTERY' box"),
        ('"Lamps" (blinds)', '"Lamp" (blind)'),
        ("what's the status of lee's glass", "what's the status of lee's glass"),
    ],
)
def test_a_sentence_keeps_its_letter_case_punctuation_and_spacing(said: str, asked: str) -> None:
    assert singular_sentence(said) == asked


def _house(*areas: Area) -> HouseSnapshot:
    return HouseSnapshot.build(
        entities=(),
        areas=areas,
        states=(),
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("connection-1"),
    )


def test_an_area_said_in_the_plural_is_found_by_its_singular_name_or_alias() -> None:
    house = _house(
        Area(AreaId("bedroom"), "Bedroom"),
        Area(AreaId("den"), "Den", aliases=("games room",)),
    )

    assert house.areas_called("Bedrooms") == {AreaId("bedroom")}
    assert house.areas_called("games rooms") == {AreaId("den")}
    assert house.areas_called("cellars") == frozenset()


def test_an_area_called_exactly_so_wins_over_one_the_singular_would_find() -> None:
    house = _house(Area(AreaId("stair"), "Stair"), Area(AreaId("stairs"), "Stairs"))

    assert house.areas_called("stairs") == {AreaId("stairs")}
    assert house.areas_called("stair") == {AreaId("stair")}


def test_an_areas_id_still_comes_before_the_singular_of_a_name() -> None:
    house = _house(Area(AreaId("sheds"), "Workshop"), Area(AreaId("outhouse"), "Shed"))

    assert house.areas_called("sheds") == {AreaId("sheds")}
    assert house.areas_called("workshops") == {AreaId("sheds")}
    assert house.areas_called("outhouses") == frozenset(), "an id is never made singular"


def test_every_area_the_singular_joins_is_returned() -> None:
    house = _house(
        Area(AreaId("shed"), "Shed"),
        Area(AreaId("lean_to"), "Lean-to", aliases=("shed",)),
        Area(AreaId("garage"), "Garage"),
    )

    assert house.areas_called("sheds") == {AreaId("shed"), AreaId("lean_to")}


def test_a_one_word_plural_finds_no_area_when_another_area_holds_the_word_too() -> None:
    house = _house(Area(AreaId("bedroom"), "Bedroom"), Area(AreaId("guest"), "Guest Bedroom"))

    assert house.areas_called("bedrooms") == frozenset(), "the bedrooms may be both of them"
    assert house.areas_called("bedroom") == {AreaId("bedroom")}, "said exactly, it is the one"
    assert house.areas_called("guest bedrooms") == {AreaId("guest")}, "two words are a name"

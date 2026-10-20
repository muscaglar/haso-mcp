"""`RoutineNames` and `routine_key`: which routine a WHOLE sentence names, and how the two compare.

A sentence names a routine by its id said as words or by one of its `phrases`, in any case, with
any punctuation but `'`, and with or without spaces. Nothing else names one: a longer sentence, a
client the door of `run_routine` turns away, or a name another routine is said by too.
"""

from __future__ import annotations

import string
import unicodedata
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haso_house.domain import (
    MAX_ROUTINE_PHRASES,
    Client,
    InvalidValueError,
    PolicyDocument,
    Routine,
    RoutineId,
    RoutineNames,
    Scope,
    routine_key,
)
from haso_house.testing import (
    GOODNIGHT_SCRIPT,
    WELCOME_SCRIPT,
    elm_policy,
    kitchen_node,
    operator_client,
    voice_client,
)

NAMES = RoutineNames.of(elm_policy().routines)
KITCHEN = kitchen_node()


def _routine(routine_id: str, *phrases: str) -> Routine:
    return Routine(RoutineId(routine_id), GOODNIGHT_SCRIPT, "Done.", phrases=phrases)


def _named(sentence: str, client: Client = KITCHEN) -> RoutineId | None:
    routine = NAMES.named(sentence, client)
    return None if routine is None else routine.routine_id


# ------------------------------------------------------------------------------------------------
# The key: NFKC, case folded, U+2019 read as `'`, other punctuation marks and spaces left out.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "key"),
    [
        ("Goodnight.", "goodnight"),
        ("Good night!", "goodnight"),
        ("  GOOD\tNIGHT  ", "goodnight"),
        ("\uff27\uff4f\uff4f\uff44\u3000\uff4e\uff49\uff47\uff48\uff54", "goodnight"),  # wide
        ("Stra\u00dfe", "strasse"),  # case FOLDED, not merely lowered
        ("Cafe\u0301", "caf\u00e9"),  # NFKC composes what a keyboard wrote in two
        ("We\u2019re off to bed.", "we'reofftobed"),
        ("we're off to bed", "we'reofftobed"),
        ("lights-out", "lightsout"),
        ("\u00bfBuenas noches?", "buenasnoches"),
        ("\u00ab Bonne nuit \u00bb", "bonnenuit"),
        ("tv+lights", "tv+lights"),  # a symbol is no punctuation mark
        ("... !", ""),
    ],
)
def test_a_name_is_compared_as_it_sounds_near_enough(said: str, key: str) -> None:
    assert routine_key(said) == key


@given(st.text())
def test_a_key_holds_no_space_and_no_punctuation_mark_but_the_apostrophe(text: str) -> None:
    key = routine_key(text)

    assert not any(char.isspace() for char in key)
    assert all(char == "'" or unicodedata.category(char)[0] != "P" for char in key)


@given(st.lists(st.text(alphabet=string.ascii_letters, min_size=1), min_size=1, max_size=6))
def test_how_the_words_are_spaced_cased_or_punctuated_never_matters(words: list[str]) -> None:
    said = " ".join(words)

    assert routine_key("".join(words)) == routine_key(said)
    assert routine_key(said.upper()) == routine_key(said.lower())
    assert routine_key(f"\u201c{'... '.join(words)}!\u201d") == routine_key(said)


def test_an_id_is_said_with_every_run_of_its_joining_marks_as_one_space() -> None:
    assert _routine("welcome_home").words == "welcome home"
    assert _routine("Movie.Night+v2--late").words == "Movie Night v2 late"
    assert _routine("_").words == ""
    assert _routine("goodnight", "time for bed").names == ("goodnight", "time for bed")


# ------------------------------------------------------------------------------------------------
# Which sentence names which routine, and for whom.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sentence", "routine"),
    [
        ("goodnight", "goodnight"),
        ("Good night.", "goodnight"),
        ("time for bed", "goodnight"),  # a phrase of policy.yaml
        ("Time for bed!", "goodnight"),
        ("We\u2019re off to bed.", "goodnight"),  # a transcriber's curly apostrophe
        ("welcome home", "welcome_home"),
        ("WelcomeHome", "welcome_home"),
    ],
)
def test_the_whole_sentence_names_a_routine_by_its_id_or_a_phrase(
    sentence: str, routine: str
) -> None:
    assert _named(sentence) == routine


@pytest.mark.parametrize(
    "sentence",
    [
        "good night everyone",
        "please, good night",
        "goodnight lights",
        "time for bed soon",
        "were off to bed",  # the apostrophe is kept: an owner who wants both writes both
        "welcome_home_now",
        "turn on the kitchen light",
        "?!",  # no key at all, so no routine with an empty one either
    ],
)
def test_a_sentence_that_holds_more_or_less_than_a_name_names_nothing(sentence: str) -> None:
    assert _named(sentence) is None


@pytest.mark.parametrize(
    "client",
    [
        replace(KITCHEN, scopes=frozenset({Scope.HOUSE_READ, Scope.NODE_SELF})),
        voice_client("retired-node", area="study", suspended=True),
        operator_client("laptop"),
    ],
    ids=["no house:act", "suspended", "an operator"],
)
def test_for_a_client_that_may_not_call_run_routine_no_sentence_names_a_routine(
    client: Client,
) -> None:
    # Its sentence goes on as any other does: the routines are not its to run, nor to learn of.
    assert _named("Good night.", client) is None
    assert _named("Good night.") == "goodnight"


# ------------------------------------------------------------------------------------------------
# What a routine may be said by, and that no sentence names two.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phrase",
    ["", "x" * 61, "time for\nbed", "time for bed\u200b", "\u202etime for bed", "... !", "\u3000"],
    ids=["empty", "61", "two lines", "zero width", "direction", "no letter", "only a space"],
)
def test_a_phrase_is_one_printable_line_of_at_most_sixty_characters_that_says_something(
    phrase: str,
) -> None:
    _routine("goodnight", "x" * 60, "\u304a\u3084\u3059\u307f", "nap time 2", "We\u2019re off!")
    with pytest.raises(InvalidValueError):
        _routine("goodnight", phrase)


def test_a_routine_has_at_most_eight_phrases() -> None:
    phrases = [f"phrase {number}" for number in range(MAX_ROUTINE_PHRASES + 1)]

    assert len(_routine("goodnight", *phrases[:-1]).phrases) == MAX_ROUTINE_PHRASES
    with pytest.raises(InvalidValueError):
        _routine("goodnight", *phrases)


@pytest.mark.parametrize(
    "second",
    [
        _routine("good_night"),
        _routine("siesta", "Good night!"),
        Routine(RoutineId("welcome"), WELCOME_SCRIPT, "Hello.", phrases=("Time-for-bed",)),
    ],
    ids=["an id", "a phrase said as an id", "a phrase said as a phrase"],
)
def test_no_policy_document_holds_two_routines_one_sentence_would_name(second: Routine) -> None:
    first = _routine("goodnight", "time for bed")

    with pytest.raises(InvalidValueError):
        RoutineNames.of([first, second])
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, routines=(first, second))


def test_within_one_routine_a_repeated_name_is_only_redundant() -> None:
    goodnight = _routine("good_night", "Goodnight", "good night!")

    names = RoutineNames.of([goodnight, _routine("_"), _routine("-")])

    assert dict(names.by_key) == {"goodnight": goodnight}  # an id of `_` or `-` names nothing
    assert PolicyDocument(serial=1, routines=(goodnight,)).routines == (goodnight,)

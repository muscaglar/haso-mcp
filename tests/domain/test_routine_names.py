"""`RoutineNames` and `routine_key`: which routine a WHOLE sentence names, and how the two compare.

A sentence names a routine by its id said as words or by one of its `phrases`, in any case, with
any punctuation but `'`, with or without spaces, and with the polite words a request is dressed in.
Nothing else names one: a longer sentence, a client the door of `run_routine` turns away, or a name
another routine is said by too.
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
    RoutineLength,
    RoutineNames,
    Scope,
    SpokenConfig,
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
    return _named_among(NAMES, sentence, client)


def _named_among(names: RoutineNames, sentence: str, client: Client = KITCHEN) -> RoutineId | None:
    found = names.named(sentence, client)
    return None if found is None else found.routine.routine_id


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
    "sentence",
    [
        "please good night",
        "Good night, please.",
        "Can you, good night?",
        "could you good night",
        "Would you good night?",
        "Please, can you good night",
        "Could you please good night?",
        "WOULD YOU, please - good night - please!",
        "please time for bed",
    ],
)
def test_polite_words_at_either_end_of_a_name_change_nothing(sentence: str) -> None:
    assert _named(sentence) == "goodnight"


@pytest.mark.parametrize(
    "sentence",
    [
        "please",
        "can you",
        "can you please",
        "please could you, please",
        "good, please, night",  # in the middle it is part of what was said
        "can we good night",
        "I want good night",
        "good night for me",
        "good night can you",
        "please please good night",  # one, and not whatever a transcriber repeats
        "please can you could you good night",
        "canyou good night",
    ],
)
def test_nothing_but_whole_polite_words_at_the_ends_is_left_out(sentence: str) -> None:
    assert _named(sentence) is None


def test_a_name_that_holds_polite_words_is_compared_as_it_was_declared() -> None:
    names = RoutineNames.of([_routine("lamp", "can you see"), _routine("sea", "see please")])

    assert _named_among(names, "Can you see?") == "lamp"
    assert _named_among(names, "Please can you see?") is None  # left without both: "see"
    assert _named_among(names, "see, please") == "sea"
    assert _named_among(names, "see") is None


def test_a_sentence_is_taken_as_it_was_said_before_its_polite_words_are_left_out() -> None:
    names = RoutineNames.of([_routine("plain", "lamp"), _routine("polite", "please lamp")])

    assert _named_among(names, "please lamp") == "polite"
    assert _named_among(names, "lamp please") == "plain"


def test_anybody_is_told_what_a_sentence_names_where_no_client_asks() -> None:
    # What `save_scene` may not take, and what `policy_explain` says was left out.
    found = NAMES.anybodys("Good night, please")

    assert found is not None
    assert found.routine.routine_id == "goodnight"
    assert NAMES.anybodys("good evening") is None


def _timed(routine_id: str, *phrases: str, plain: tuple[str, ...] = ()) -> Routine:
    length = RoutineLength(15, 1440, "Done for {length}.", phrases)
    return replace(_routine(routine_id, *plain), length=length)


FOUNTAIN = RoutineNames.of(
    [
        _timed(
            "fountain_off",
            "turn off the fountain for {length}",
            "for {length} no fountain",
            plain=("turn off the fountain",),
        ),
        _routine("goodnight"),
    ]
)


@pytest.mark.parametrize(
    ("sentence", "minutes"),
    [
        ("Turn off the fountain", None),
        ("fountain off", None),
        ("Turn off the fountain for six hours.", 360),
        ("Turn off the fountain, for the next 6 hours!", 360),
        ("TURN OFF THE FOUNTAIN FOR 6H", 360),
        ("turn off the foun tain for an hour and a half", 90),
        ("Turn off the fountain for an hour and a half.", 90),  # as a transcriber ends a sentence
        ("Turn off the fountain for two hours and a quarter, please.", 135),
        ("turn off the fountain for 1.5 hours", 90),  # never 15 hours
        ("turn off the fountain for 1\u00bd hours", 90),
        ("turn off the fountain \u2014 for an hour", 60),
        ("For half an hour, no fountain", 30),
        ("Can you turn off the fountain for two hours, please?", 120),
        ("Please turn off the fountain for a week and an hour", 10140),  # said: policy refuses it
    ],
)
def test_a_sentence_with_a_length_in_it_names_the_routine_and_the_minutes(
    sentence: str, minutes: int | None
) -> None:
    found = FOUNTAIN.named(sentence, KITCHEN)

    assert found is not None
    assert (found.routine.routine_id, found.minutes) == ("fountain_off", minutes)
    assert FOUNTAIN.anybodys(sentence) == found


@pytest.mark.parametrize(
    "sentence",
    [
        "turn off the fountain for",
        "turn off the fountain for 6",
        "turn off the fountain for a few hours",
        "turn off the fountain for 6-8 hours",
        "turn off the fountain for six hours or so",
        "turn off the fountain for six hours in the garden",
        "turn off the fountain six hours",
        "turn off the big fountain for six hours",
        "turn off the fountain for the evening",
        "turn off the fountain for {length}",
        "goodnight for six hours",  # that routine has no such phrase
        "for six hours",
        "six hours",
    ],
)
def test_a_sentence_whose_length_is_not_whole_and_in_its_place_names_nothing(sentence: str) -> None:
    assert FOUNTAIN.named(sentence, KITCHEN) is None


def test_a_sentence_with_a_length_names_nothing_to_a_client_that_may_not_run_it() -> None:
    said = "turn off the fountain for six hours"

    assert (
        FOUNTAIN.named(said, replace(KITCHEN, routines=frozenset({RoutineId("goodnight")}))) is None
    )
    assert FOUNTAIN.named(said, replace(KITCHEN, scopes=frozenset({Scope.HOUSE_READ}))) is None


def test_a_routine_a_client_may_not_run_does_not_hide_the_one_it_may() -> None:
    # "please lamp" is another routine's own words: to a client without that one, only politeness.
    names = RoutineNames.of([_routine("plain", "lamp"), _routine("polite", "please lamp")])
    guest = replace(KITCHEN, routines=frozenset({RoutineId("plain")}))

    assert _named_among(names, "please lamp", guest) == "plain"


@pytest.mark.parametrize(
    ("least", "most", "limits"),
    [
        (15, 1440, "between fifteen minutes and a day"),
        (60, 60, "an hour only"),
        (1, 10080, "between one minute and seven days"),
    ],
)
def test_the_limits_of_a_length_are_said_as_a_person_says_them(
    least: int, most: int, limits: str
) -> None:
    length = RoutineLength(least, most, "Done.")

    assert length.limits == limits
    assert (length.allows(least), length.allows(most)) == (True, True)
    assert (length.allows(least - 1), length.allows(most + 1)) == (False, False)


@pytest.mark.parametrize(
    ("say", "reply"),
    [
        ("Off until {until}.", "Off until noon."),
        ("Off for {length}.", "Off for six hours."),
        ("{length}, so until {until}, {until}.", "six hours, so until noon, noon."),
        ("Off.", "Off."),
    ],
)
def test_the_reply_of_a_length_says_how_long_or_until_when(say: str, reply: str) -> None:
    length = RoutineLength(15, 1440, say)

    assert length.reply(360, "noon") == reply
    # With no words for the end nothing is said of it, rather than a sentence with a hole in it.
    assert length.reply(360, None) == (None if "{until}" in say else reply)


@pytest.mark.parametrize(
    ("least", "most", "say", "phrases"),
    [
        (0, 10, "Done.", ()),
        (10, 9, "Done.", ()),
        (1, 10081, "Done.", ()),
        (1, 10, "Done {soon}.", ()),
        (1, 10, "", ()),
        (1, 10, "Done.", ("off",)),
        (1, 10, "Done.", ("off {length}",) * 9),
    ],
)
def test_a_length_checks_itself(least: int, most: int, say: str, phrases: tuple[str, ...]) -> None:
    with pytest.raises(InvalidValueError):
        RoutineLength(least, most, say, phrases)


def test_a_policy_document_holds_four_lengths_and_no_end_it_cannot_say() -> None:
    timed = tuple(_timed(f"routine_{number}") for number in range(5))
    until = replace(timed[0], length=RoutineLength(1, 10, "Until {until}."))
    zoned = SpokenConfig(timezone="Europe/London")

    PolicyDocument(serial=1, routines=timed[:4])
    PolicyDocument(serial=1, routines=(until,), spoken=zoned)
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, routines=timed)
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, routines=(until,))
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, routines=(until,), spoken=replace(zoned, language=None))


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

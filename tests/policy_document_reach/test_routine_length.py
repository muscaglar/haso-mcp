"""`routines[].length`: the length of time a routine takes, parsed or refused by its path."""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import MAX_TIMED_ROUTINES, RoutineLength
from haso_house.policy import parse_policy
from tests.policy_document_reach.policy_files import SECRET, refusal_of

SCRIPT = {"domain": "script", "platform": "script", "unique_id": "elm-fountain-off"}
LENGTH: dict[str, object] = {
    "min": 15,
    "max": 1440,
    "phrases": ["turn off the fountain for {length}"],
    "say": "The fountain is off until {until}.",
}
MARKS = "must hold {length} exactly once, a letter or a digit beside it, and no other brace"
REPLY = "must hold no brace but those of {until} and {length}"
RANGE = "must be 1 to 10080"
SAME = "once case, punctuation and spaces are left out"


def fountain(routine_id: str = "fountain_off", **keys: object) -> dict[str, object]:
    return {"id": routine_id, "script": SCRIPT, "say": "The fountain is off.", **keys}


def length(**keys: object) -> dict[str, object]:
    return LENGTH | keys


def file_of(*routines: dict[str, object], **keys: object) -> dict[str, Any]:
    spoken = {"spoken": {"timezone": "Europe/London"}}
    return {"serial": 3, "routines": list(routines), **spoken, **keys}


def test_a_routine_may_take_a_length_and_need_not() -> None:
    document = parse_policy(file_of(fountain(length=length()), fountain("lamp_off")))

    timed, plain = document.routines
    assert timed.length == RoutineLength(
        15, 1440, "The fountain is off until {until}.", ("turn off the fountain for {length}",)
    )
    assert timed.say == "The fountain is off."  # said after a run with no length, as before
    assert plain.length is None


def test_the_phrases_of_a_length_are_optional_and_its_say_may_name_neither() -> None:
    sparse = {"min": 1, "max": 10080, "say": "Off for a while."}

    (routine,) = parse_policy({"serial": 3, "routines": [fountain(length=sparse)]}).routines

    assert routine.length == RoutineLength(1, 10080, "Off for a while.")


@pytest.mark.parametrize(
    ("broken", "key", "problem"),
    [
        ({"min": 0}, "min", RANGE),
        ({"min": -15}, "min", RANGE),
        ({"min": 10081, "max": 10081}, "min", RANGE),
        ({"max": 10081}, "max", RANGE),
        ({"max": 14}, "max", "must not be below min"),
        ({"min": 15.5}, "min", "must be a whole number"),
        ({"min": True}, "min", "must be a whole number"),
        ({"max": "1440"}, "max", "must be a whole number"),
        ({"phrases": "off for {length}"}, "phrases", "must be a list"),
        ({"phrases": [f"off {n} for {{length}}" for n in range(9)]}, "phrases",
         "must hold at most 8 phrases"),
        ({"phrases": [SECRET]}, "phrases[0]", MARKS),
        ({"phrases": ["off for {length} and {length}"]}, "phrases[0]", MARKS),
        ({"phrases": ["{length}"]}, "phrases[0]", MARKS),
        ({"phrases": ["... {length}!"]}, "phrases[0]", MARKS),
        ({"phrases": ["off for {Length}"]}, "phrases[0]", MARKS),
        ({"phrases": ["off for {length} in {room}"]}, "phrases[0]", MARKS),
        ({"phrases": ["off} for {length}"]}, "phrases[0]", MARKS),
        ({"phrases": ["x" * 53 + "{length}"]}, "phrases[0]",
         "must be one printable line of 1 to 60 characters, with a letter or a digit"),
        ({"say": f"{SECRET} until {{end}}."}, "say", REPLY),
        ({"say": "Off until {until}, {}."}, "say", REPLY),
        ({"say": "Off until {until."}, "say", REPLY),
        ({"say": ""}, "say", "must not be empty"),
    ],
)  # fmt: skip
def test_a_length_that_could_never_be_said_or_kept_is_refused_by_its_path(
    broken: dict[str, object], key: str, problem: str
) -> None:
    error = refusal_of(file_of(fountain(length=length(**broken))))

    assert (error.path, error.problem) == (f"routines[0].length.{key}", problem)


@pytest.mark.parametrize("key", ["min", "max", "say"])
def test_the_limits_and_the_reply_of_a_length_are_required(key: str) -> None:
    written = {name: value for name, value in LENGTH.items() if name != key}

    error = refusal_of(file_of(fountain(length=written)))

    assert (error.path, error.problem) == (f"routines[0].length.{key}", "is required")


def test_a_bare_length_is_not_read_as_none() -> None:
    error = refusal_of(file_of(fountain(length=None)))

    assert error.path == "routines[0].length"
    assert "has nothing after it" in error.problem


def test_a_key_a_length_does_not_know_is_answered_with_those_it_does() -> None:
    error = refusal_of(file_of(fountain(length=length(required=True))))

    assert error.path == "routines[0].length"
    assert error.problem.endswith("(it knows: min, max, phrases, say)")


def test_braces_in_a_plain_phrase_stay_plain_text() -> None:
    (routine,) = parse_policy(file_of(fountain(phrases=["off for {length}"]))).routines

    assert routine.phrases == ("off for {length}",)
    assert routine.length is None


@pytest.mark.parametrize(
    ("keys", "zoned"),
    [
        ({"spoken": {"timezone": "Europe/London"}}, True),
        ({"spoken": {}, "weather": {"timezone": "Europe/London"}}, True),
        ({"spoken": {}}, False),
        ({"spoken": {}, "weather": {}}, False),  # UTC by default, which nobody chose
        ({"spoken": {"language": "none", "timezone": "Europe/London"}}, False),
    ],
    ids=["its own zone", "the weather's zone", "no zone", "a weather with no zone", "no language"],
)
def test_an_end_is_only_promised_where_it_can_be_said(keys: dict[str, Any], zoned: bool) -> None:
    if "weather" in keys:
        entity = {"domain": "weather", "platform": "met", "unique_id": "elm-home"}
        keys = keys | {"weather": {"entity": entity, **keys["weather"]}}
    says_how_long = length(say="The fountain is off for {length}.")

    parse_policy(file_of(fountain(length=says_how_long), **keys))
    if zoned:
        parse_policy(file_of(fountain(length=length()), **keys))
        return
    error = refusal_of(file_of(fountain(length=length()), **keys))

    assert error.path == "routines[0].length.say"
    assert error.problem.startswith("holds {until}, which cannot be said: ")


def test_at_most_four_routines_take_a_length_because_a_model_is_told_each_limit() -> None:
    quiet = length(phrases=[])
    timed = [fountain(f"fountain_{number}", length=quiet) for number in range(MAX_TIMED_ROUTINES)]

    parse_policy(file_of(*timed, fountain("lamp_off")))
    error = refusal_of(file_of(*timed, fountain("one_more", length=quiet)))

    assert (error.path, error.problem) == ("routines", "must hold at most 4 routines with a length")


@pytest.mark.parametrize(
    ("first", "second", "path", "earlier"),
    [
        (
            fountain(length=length()),
            fountain("pump_off", length=length(phrases=["Turn off the fountain, for {length}!"])),
            "routines[1].length.phrases[0]",
            "routines[0].length.phrases[0]",
        ),
        (
            fountain(length=length()),
            fountain("pump_off", phrases=["dark", "turn off the fountain for an hour"]),
            "routines[0].length.phrases[0]",
            "routines[1].phrases[1]",
        ),
        (
            fountain("pump_off_for_an_hour"),
            fountain(length=length(phrases=["pump off for {length}"])),
            "routines[1].length.phrases[0]",
            "routines[0].id",
        ),
        (
            fountain(length=length()),
            fountain(
                "pump_off", length=length(phrases=["turn off the fountain for the next {length}"])
            ),
            "routines[1].length.phrases[0]",
            "routines[0].length.phrases[0]",
        ),
        (
            fountain(length=length()),
            fountain("pump_off", length=length(phrases=["turn off the fountain for the {length}"])),
            "routines[1].length.phrases[0]",
            "routines[0].length.phrases[0]",
        ),
        (
            fountain("pump_off", length=length(phrases=["turn off the fountain for a {length}"])),
            fountain(length=length()),
            "routines[1].length.phrases[0]",
            "routines[0].length.phrases[0]",
        ),
        (
            fountain(length=length(phrases=["off for {length} and a half"])),
            fountain("pump_off", length=length(phrases=["off for {length}"])),
            "routines[1].length.phrases[0]",
            "routines[0].length.phrases[0]",
        ),
        (
            fountain("pump_off"),
            fountain(phrases=["off for a day"], length=length(phrases=["off for {length}"])),
            "routines[1].length.phrases[0]",
            "routines[1].phrases[0]",
        ),
        (
            fountain("pump_off"),
            fountain(phrases=["please off for a day"], length=length(phrases=["off for {length}"])),
            "routines[1].length.phrases[0]",
            "routines[1].phrases[0]",
        ),
    ],
    ids=["the same words", "a plain phrase of the later one", "an id", "a longer phrase",
         "the article of the next six hours", "the article of a half hour", "a half beside it",
         "its own plain phrase, which would drop the length", "the same with a polite word"],
)  # fmt: skip
def test_no_sentence_means_two_things(
    first: dict[str, object], second: dict[str, object], path: str, earlier: str
) -> None:
    error = refusal_of(file_of(first, second))

    assert (error.path, error.problem) == (path, f"repeats {earlier}, {SAME}")


def test_two_routines_may_say_a_length_in_words_that_differ() -> None:
    lamp = length(phrases=["turn off the lamp for {length}", "lamp off for {length}"])

    document = parse_policy(file_of(fountain(length=length()), fountain("lamp_off", length=lamp)))

    assert len(document.routines) == 2

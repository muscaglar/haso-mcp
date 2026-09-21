"""The server decides from the transcript alone whether the person said a number."""

from __future__ import annotations

import inspect
import math
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.policy.rules import stated_by_user

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=400)

SMALL = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
]  # fmt: skip
TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
NUMBER_WORDS = [*SMALL, *TENS, "hundred"]


def spell(number: int, joiner: str = " ") -> str:
    """English words for 0 to 100, written independently of the code under test."""
    if number == 100:
        return "one hundred"
    if number < 20:
        return SMALL[number]
    tens, unit = divmod(number, 10)
    return TENS[tens - 2] + (joiner + SMALL[unit] if unit else "")


@pytest.mark.parametrize(
    "transcript",
    [
        "set the lounge heating to 23",
        "set the lounge heating to 23.",
        "23 degrees in the lounge please",
        "make it 23°C",
        "make it 23C",
        "is 23% too loud?",
        "stell die Heizung im Wohnzimmer auf 23 Grad",
        "mets le chauffage du salon à 23 degrés",
        "pon la calefacción a 23 grados",
        "set it to \N{ARABIC-INDIC DIGIT TWO}\N{ARABIC-INDIC DIGIT THREE}",
        "set it to \N{DEVANAGARI DIGIT TWO}\N{DEVANAGARI DIGIT THREE}",
        "somewhere between 18-23",
    ],
)
def test_a_number_written_in_digits_is_found_in_any_language(transcript: str) -> None:
    assert stated_by_user(23, transcript)


@pytest.mark.parametrize("transcript", ["set it to 21.5", "auf 21,5 Grad", "21.50 please"])
def test_a_decimal_is_found_with_a_point_or_a_comma(transcript: str) -> None:
    assert stated_by_user(21.5, transcript)
    assert not stated_by_user(21, transcript)
    assert not stated_by_user(5, transcript)


def test_every_english_number_from_zero_to_one_hundred_is_found_and_no_other() -> None:
    def found_in(transcript: str) -> list[int]:
        return [candidate for candidate in range(-5, 206) if stated_by_user(candidate, transcript)]

    heard = {
        n: found_in(f"please set the lounge heating to {spell(n)} degrees") for n in range(101)
    }

    # One comparison of the whole table, so a failure lists every number that went wrong.
    assert heard == {number: [number] for number in range(101)}


@pytest.mark.parametrize(
    "transcript",
    ["Twenty-Three degrees", "TWENTY THREE", "twenty\nthree", "make it twenty   three, thanks"],
)
def test_number_words_are_found_whatever_their_case_hyphen_or_spacing(transcript: str) -> None:
    assert stated_by_user(23, transcript)
    assert not stated_by_user(20, transcript)
    assert not stated_by_user(3, transcript)


def test_a_hundred_is_found_with_or_without_the_article() -> None:
    assert stated_by_user(100, "volume to a hundred percent")
    assert stated_by_user(100, "volume to one hundred")
    assert not stated_by_user(1, "volume to one hundred")


def test_a_decimal_spelled_in_words_is_found_as_one_number() -> None:
    transcript = "set it to twenty one point five"

    assert stated_by_user(21.5, transcript)
    assert not stated_by_user(21, transcript)
    assert not stated_by_user(5, transcript)


def test_several_numbers_in_one_turn_are_each_found() -> None:
    transcript = "lights one two and three to fifty five percent, no, 60"

    for said in (1, 2, 3, 55, 60):
        assert stated_by_user(said, transcript)
    for unsaid in (5, 50, 12, 23, 6):
        assert not stated_by_user(unsaid, transcript)


@pytest.mark.parametrize(
    "transcript",
    [
        "room 123",
        "the a23 bus",
        "version 1.2.23",
        "set it to 230",
        "set it to 2.3",
        "set it to 23.5",
        "set it to 23.4",
        "set it to 23.01",
        "channel 0.23",
        "about twenty",
        "three of them",
        "",
        "   ",
        "turn the heating up a lot",
        "set the heating to twenty. Three lamps off please",
        "set the heating to twenty, and three lamps off",
        "twenty, three",
        "twenty; three",
        "twenty and three",
        "twenty - three",
        "twenty\N{EN DASH}three",
        "twenty\N{ZERO WIDTH SPACE}three",
        'say "twenty" three times',
        "twenty (three lamps)",
        "20 three",
        "twenty 3",
        "keep the heating on until 23:00",
        "at 7:23 tomorrow",
    ],
)
def test_a_number_that_is_not_in_the_transcript_is_never_found(transcript: str) -> None:
    assert not stated_by_user(23, transcript)


@pytest.mark.parametrize(
    ("transcript", "said", "never_said"),
    [
        ("set the heating to twenty. Three lamps off please", (20, 3), (23,)),
        ("volume to fifty, five minutes from now turn it down", (50, 5), (55,)),
        ("turn the volume up to fifty and one more thing, lights off", (50, 1), (51,)),
        ("minus twenty and three", (-20, 3), (-23, 23, 20, -3)),
        ("twenty eleven", (20, 11), (31,)),
        ("ninety ten", (90, 10), (100,)),
        ("twenty zero", (20, 0), ()),
        ("one hundred, and five", (100, 5), (105,)),
        ("twenty one. Point five", (21,), (21.5, 5, 0.5)),
    ],
)
def test_two_words_are_one_number_only_across_white_space_or_a_hyphen(
    transcript: str, said: tuple[float, ...], never_said: tuple[float, ...]
) -> None:
    for number in said:
        assert stated_by_user(number, transcript), number
    for number in never_said:
        assert not stated_by_user(number, transcript), number


def test_a_connecting_word_that_no_number_follows_does_not_spoil_the_number_before_it() -> None:
    assert stated_by_user(100, "volume to one hundred and the lounge lights off")
    assert stated_by_user(20, "set it to twenty point taken")
    assert not stated_by_user(5, "at this point five lamps")


def test_a_time_of_day_is_not_a_number_somebody_asked_for() -> None:
    for part in (7, 30, 23, 0):
        assert not stated_by_user(part, "wake me at 7:30 and keep the heating on until 23:00")
    assert stated_by_user(23, "set it to: 23")


@pytest.mark.parametrize(
    "transcript",
    [
        "two hundred",
        "2 hundred",
        "one hundred and five",
        "five thousand",
        "5 thousand",
        "5,000",
        "1.000.000",
        "21.125",
        "point five",
        "21 point 5",
        "21 point five",
        "21,7 point five",
        "one two point five",
        "one point two point three",
        "one point fifteen",
    ],
)
def test_a_phrase_that_cannot_be_read_in_full_states_no_part_of_itself(transcript: str) -> None:
    for part in (0.5, 1, 1.2, 2, 2.3, 3, 5, 15, 21, 21.5, 100, 105, 125, 200, 1000, 5000):
        assert not stated_by_user(part, transcript), part


def test_foreign_words_and_odd_numerals_are_not_mistaken_for_english_numbers() -> None:
    assert not stated_by_user(9, "b\N{LATIN SMALL LETTER E WITH ACUTE}nine")
    assert not stated_by_user(1, "someone")
    assert not stated_by_user(0.5, "\N{VULGAR FRACTION ONE HALF} way")
    assert not stated_by_user(8, "chapter \N{ROMAN NUMERAL EIGHT}")


def test_a_negative_number_is_found_only_with_its_sign() -> None:
    assert stated_by_user(-5, "set the freezer to minus five")
    assert stated_by_user(-5, "set the freezer to -5")
    assert stated_by_user(-5, "set the freezer to \N{MINUS SIGN}5")
    assert stated_by_user(-5.5, "negative five point five")
    assert not stated_by_user(5, "set the freezer to minus five")
    assert not stated_by_user(5, "set the freezer to -5")
    assert not stated_by_user(-5, "set the freezer to five")


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 10**400])
def test_something_that_is_not_a_number_was_never_said(value: float) -> None:
    assert not stated_by_user(value, "nan inf infinity 23 " + "9" * 400)


@pytest.mark.parametrize(
    ("value", "transcript"),
    [(True, "one 1 true"), (False, "zero 0 false"), ("35", "35"), ("warm", "warm"), (None, "none")],
)
def test_a_flag_or_a_text_is_no_number_even_when_the_transcript_holds_its_look_alike(
    value: Any, transcript: str
) -> None:
    assert not stated_by_user(value, transcript)


def test_nothing_a_client_claims_is_an_input() -> None:
    assert list(inspect.signature(stated_by_user).parameters) == ["value", "transcript"]


@PROPERTY
@given(value=st.floats(allow_nan=True, allow_infinity=True), transcript=st.text(max_size=200))
def test_it_never_raises_and_only_finds_what_digits_or_number_words_could_have_said(
    value: float, transcript: str
) -> None:
    found = stated_by_user(value, transcript)

    if found:
        lowered = transcript.casefold()
        assert any(character.isdecimal() for character in transcript) or any(
            word in lowered for word in NUMBER_WORDS
        )


@PROPERTY
@given(
    said=st.integers(min_value=0, max_value=100),
    asked=st.integers(min_value=0, max_value=100),
    in_words=st.booleans(),
    before=st.sampled_from(["set the heating to ", "volume ", "", "mach es "]),
    after=st.sampled_from([" degrees", " percent", "", ".", ", please"]),
)
def test_only_the_number_that_was_said_is_found(
    said: int, asked: int, in_words: bool, before: str, after: str
) -> None:
    transcript = before + (spell(said, "-") if in_words else str(said)) + after

    assert stated_by_user(asked, transcript) == (asked == said)


tens_words = st.sampled_from(TENS)
unit_words = st.sampled_from(SMALL[1:10])


@PROPERTY
@given(
    tens=tens_words,
    unit=unit_words,
    between=st.one_of(
        st.just("-"), st.text(alphabet=" \t\n\N{NO-BREAK SPACE}", min_size=1, max_size=3)
    ),
)
def test_a_tens_word_and_a_unit_word_are_one_number_across_white_space_or_one_hyphen(
    tens: str, unit: str, between: str
) -> None:
    transcript = f"set it to {tens}{between}{unit} lamps"
    whole, part = 20 + 10 * TENS.index(tens), SMALL.index(unit)

    assert stated_by_user(whole + part, transcript)
    assert not stated_by_user(whole, transcript)
    assert not stated_by_user(part, transcript)


@PROPERTY
@given(
    tens=tens_words,
    unit=unit_words,
    between=st.one_of(
        st.sampled_from([" and ", " or ", " to ", ". ", ", ", " - ", "--", "- ", " -"]),
        st.text(alphabet=st.characters(categories=["P", "S"]), min_size=1, max_size=4).filter(
            lambda gap: gap != "-"
        ),
    ),
)
def test_a_tens_word_and_a_unit_word_are_never_one_number_across_anything_else(
    tens: str, unit: str, between: str
) -> None:
    transcript = f"set it to {tens}{between}{unit} lamps"
    whole, part = 20 + 10 * TENS.index(tens), SMALL.index(unit)

    assert not stated_by_user(whole + part, transcript)
    assert stated_by_user(whole, transcript)
    assert stated_by_user(part, transcript)

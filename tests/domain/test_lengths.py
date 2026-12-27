"""`minutes_of` and `said_length`: a length of time in a sentence, and a length said back.

What is no length of time, whole and alone, is None: it is never guessed at, and never read as
more than was said.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haso_house.domain import MAX_ROUTINE_MINUTES, minutes_of, said_length


@pytest.mark.parametrize(
    ("said", "minutes"),
    [
        ("6 hours", 360),
        ("six hours", 360),
        ("the next 6 hours", 360),
        ("next six hours", 360),
        ("6h", 360),
        ("6 hrs", 360),
        ("Six Hours.", 360),
        ("6\u00a0hours", 360),  # a no-break space
        ("an hour and a half", 90),
        ("one and a half hours", 90),
        ("1.5 hours", 90),  # the point counts: as a name is compared, this would be 15
        ("1\u00bd hours", 90),
        ("90 minutes", 90),
        ("90min", 90),
        ("ninety minutes", 90),
        ("1 hour 30 minutes", 90),
        ("1h 30min", 90),
        ("1 hour, 30 minutes", 90),
        ("an hour and thirty minutes", 90),
        ("half an hour", 30),
        ("half a day", 720),
        ("\u00bd hour", 30),
        ("a half hour", 30),
        ("the next half hour", 30),
        ("a quarter of an hour", 15),
        ("three quarters of an hour", 45),
        ("three-quarters of an hour", 45),
        ("an hour and a quarter", 75),
        ("two and a quarter hours", 135),
        ("two hours and a quarter", 135),
        ("an hour and a half.", 90),
        ("An hour and a half,", 90),
        ("two hours and a quarter!", 135),
        ("one and a half, hours", 90),
        ("forty-five minutes", 45),
        ("forty five minutes", 45),
        ("a couple of hours", 120),
        ("the next couple of hours", 120),
        ("the next hour", 60),
        ("a minute", 1),
        ("24 hours", 1440),
        ("a day", 1440),
        ("a day and six hours", 1800),
        ("30 hours", 1800),  # understood: whether it is too long is policy's to say
        ("3 days", 4320),
        ("two weeks", 20160),
        ("ninety-nine weeks", 99 * 10080),
    ],
)
def test_a_length_is_read_from_the_words_as_they_were_said(said: str, minutes: int) -> None:
    assert minutes_of(said) == minutes


@pytest.mark.parametrize(
    "said",
    [
        "",
        "6",
        "six",
        "hours",
        "6-8 hours",
        "6 - 8 hours",
        "1:30",
        "1:30 hours",
        "1/2 hour",
        "1,5 hours",
        "-6 hours",
        "a few hours",
        "a hours",
        "the next hours",
        "the next",
        "6 hours or so",
        "about 6 hours",
        "another hour",
        "1.33 hours",
        "0 minutes",
        "0.4 minutes",
        "30 minutes 1 hour",
        "an hour an hour",
        "an hour and half an hour",
        "an hour and a half hour",
        "two hours and",
        "and two hours",
        "1 hour 20 minutes 5",
        "one day two hours three minutes",
        "one hundred minutes",
        "9999999 hours",
        "6 seconds",
        "today",
        "until six",
        "{length}",
    ],
)
def test_what_is_no_length_whole_and_alone_is_none(said: str) -> None:
    assert minutes_of(said) is None


_WORDS = st.sampled_from(
    ["the", "next", "a", "an", "half", "quarter", "quarters", "three", "twenty", "of", "and",
     "couple", "6", "1.5", "\u00bd", "0", "hour", "hours", "minutes", "min", "h", "day", "week,",
     "-"]
)  # fmt: skip


@given(st.text() | st.lists(_WORDS, max_size=8).map(" ".join))
def test_no_text_makes_it_raise_and_every_length_is_a_whole_number_of_minutes(text: str) -> None:
    minutes = minutes_of(text)

    assert minutes is None or (type(minutes) is int and minutes >= 1)


@given(st.lists(_WORDS, max_size=8))
def test_it_is_never_more_than_all_the_numbers_said_in_the_largest_unit_said(
    words: list[str],
) -> None:
    sizes = {"hour": 60, "hours": 60, "minutes": 1, "min": 1, "h": 60, "day": 1440, "week,": 10080}
    worth = {"a": 1, "an": 1, "half": 1, "quarter": 1, "three": 3, "quarters": 1, "twenty": 20,
             "couple": 2, "6": 6, "1.5": 1.5, "\u00bd": 0.5, "next": 1}  # fmt: skip
    most = sum(worth.get(word, 0) for word in words) * max(
        (sizes.get(word, 0) for word in words), default=0
    )

    assert (minutes_of(" ".join(words)) or 0) <= most


@given(st.integers(1, MAX_ROUTINE_MINUTES), st.sampled_from(["", "the next ", "next "]))
def test_a_number_of_minutes_is_exactly_that_number(minutes: int, before: str) -> None:
    assert minutes_of(f"{before}{minutes} minutes") == minutes


@pytest.mark.parametrize(
    ("minutes", "said"),
    [
        (15, "fifteen minutes"),
        (60, "an hour"),
        (90, "an hour and a half"),
        (360, "six hours"),
        (1440, "a day"),
        (1470, "a day and thirty minutes"),  # a duration in general is said to the hour from here
        (1500, "a day and an hour"),
        (MAX_ROUTINE_MINUTES, "seven days"),
    ],
)
def test_a_length_is_said_back_exact_to_the_minute(minutes: int, said: str) -> None:
    assert said_length(minutes) == said

"""A length of time in a sentence: what "for the next six hours" comes to, in whole minutes.

`minutes_of` reads the words a person used for a length, and `said_length` says one back. The
grammar is English, as every sentence of the server is, and small on purpose:

    [the next | next] amount unit [[and] amount smaller-unit]

An amount is a number in digits (a point allowed, or one of the characters for a half and the
quarters), "one" to "ninety-nine", "a", "an", "half an", "a quarter of an", "three quarters of
an" or "a couple of"; "and a half" and "and a quarter" stand before or after the unit. Anything
else is None and never a guess: "a few hours", "6-8 hours" and "another hour" are for whoever
knows the conversation. Pure: no clock, and no limit, which is policy's to set.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from fractions import Fraction
from types import MappingProxyType

from haso_house.domain.spoken_en_gb import BRITISH_ENGLISH

_AN_HOUR, _A_DAY, _A_WEEK = 60, 24 * 60, 7 * 24 * 60

MAX_ROUTINE_MINUTES = _A_WEEK
"""The longest time any routine takes: a week. policy.yaml sets the limit of each one below it."""

_ONE_OF: Mapping[str, int] = MappingProxyType(
    {"minute": 1, "min": 1, "hour": _AN_HOUR, "hr": _AN_HOUR, "h": _AN_HOUR, "day": _A_DAY,
     "week": _A_WEEK}
)  # fmt: skip
_UNITS: Mapping[str, int] = MappingProxyType(
    {**_ONE_OF, **{f"{unit}s": size for unit, size in _ONE_OF.items() if unit != "h"}}
)
"""Every word for a unit, in minutes: those of `_ONE_OF`, and their plurals."""

_ARTICLES = ("a", "an")
_HALF, _QUARTER = Fraction(1, 2), Fraction(1, 4)
_PARTS: Mapping[str, Fraction] = MappingProxyType({"half": _HALF, "quarter": _QUARTER})
"""What "and a" can add of one unit."""
_LAST_WORDS = _UNITS.keys() | _PARTS.keys()
"""The words that a length can end in, where a sentence has its full stop or a comma."""
_TEENS = (
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
    "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
)  # fmt: skip
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_NUMBERS: Mapping[str, int] = MappingProxyType(
    {word: number for number, word in enumerate(_TEENS, start=1)}
    | {word: 10 * number for number, word in enumerate(_TENS, start=2)}
    | {
        f"{ten} {one}": 10 * tens + ones
        for tens, ten in enumerate(_TENS, start=2)
        for ones, one in enumerate(_TEENS[:9], start=1)
    }
)
_PHRASES: Mapping[str, Fraction] = MappingProxyType(
    {
        **{f"half {article}": _HALF for article in _ARTICLES},
        "half": _HALF,
        "a half": _HALF,
        **{f"a quarter of {article}": _QUARTER for article in _ARTICLES},
        **{f"three quarters of {article}": 3 * _QUARTER for article in _ARTICLES},
        "a couple of": Fraction(2),
        **{word: Fraction(number) for word, number in _NUMBERS.items()},
    }
)
"""Every amount in words but the bare article, which is one."""
_MOST_WORDS = 4
"""The most words of one amount: "three quarters of an"."""

_CHARACTERS = {"\u00bc": _QUARTER, "\u00bd": _HALF, "\u00be": 3 * _QUARTER}
_IN_DIGITS = re.compile(
    r"(?:(?P<number>\d{1,6}\.\d{1,6})|(?P<whole>\d{1,6})?(?P<part>[\u00bc\u00bd\u00be])?)"
    r"(?P<unit>[a-z]\S*)?",
    re.ASCII,
)
"""A number as a transcriber writes it, with its unit joined to it or not: `6`, `1.5`, `90min`."""

type _Token = Fraction | str


def minutes_of(text: str) -> int | None:
    """The whole minutes `text` says, 1 or more, when it is a length of time and nothing else.

    None for anything else: a word that belongs to no length, a unit after a smaller one, no
    whole number of minutes ("1.33 hours"), or none at all ("0 minutes").
    """
    tokens = _tokens(text)
    after = _after_next(tokens)
    found = _length(tokens[after:])
    if found is None and after:  # "the next hour": the article is not said twice
        found = _length(["a", *tokens[after:]])
    if found is None or found.denominator != 1 or found < 1:
        return None
    return int(found)


def said_length(minutes: int) -> str:
    """A length as a person says it, exact to the minute: "six hours", "a day and an hour"."""
    days, rest = divmod(minutes, _A_DAY)
    said = [BRITISH_ENGLISH.duration(60 * part) for part in (days * _A_DAY, rest) if part]
    return " and ".join(said) or BRITISH_ENGLISH.duration(0)


def _tokens(text: str) -> list[_Token]:
    """The words of `text`, each number in digits as its value; a hyphen joins only letters."""
    tokens: list[_Token] = []
    for word in text.casefold().split():
        found = _IN_DIGITS.fullmatch(word)
        if found is None or not any(found.group("number", "whole", "part")):
            tokens.extend(_word(part) for part in word.split("-"))
            continue
        part = _CHARACTERS.get(found["part"] or "", Fraction(0))
        tokens.append(Fraction(found["number"] or found["whole"] or 0) + part)
        if found["unit"] is not None:
            tokens.append(_word(found["unit"]))
    return tokens


def _word(word: str) -> str:
    """`word`, less the punctuation after one that may be the last: "6 hours." and "a half."."""
    bare = word
    while bare and unicodedata.category(bare[-1])[0] == "P":
        bare = bare[:-1]
    return bare if bare in _LAST_WORDS else word


def _after_next(tokens: Sequence[_Token]) -> int:
    """How many words "the next" takes at the front; 0 without it."""
    if tokens[:2] == ["the", "next"]:
        return 2
    return 1 if tokens[:1] == ["next"] else 0


def _length(tokens: Sequence[_Token]) -> Fraction | None:
    """The minutes ALL of `tokens` say: a span, and at most one more of a smaller unit."""
    first = _span(tokens, 0)
    if first is None:
        return None
    minutes, unit, at = first
    if at == len(tokens):
        return minutes
    second = _span(tokens, at + 1 if tokens[at] == "and" else at)
    if second is None or second[1] >= unit or second[2] != len(tokens):
        return None
    return minutes + second[0]


def _span(tokens: Sequence[_Token], at: int) -> tuple[Fraction, int, int] | None:
    """An amount and its unit from `at`: the minutes, the unit's size, and where it ends."""
    amount, after = _amount(tokens, at)
    if amount is None:
        return None
    part, after = _and_a_part(tokens, after)
    unit = tokens[after] if after < len(tokens) else None
    if not isinstance(unit, str) or unit not in _UNITS:
        return None
    if after == at + 1 and tokens[at] in _ARTICLES and unit not in _ONE_OF:
        return None  # "a hours", and "the next hours", which is no number of them
    if not part:
        part, end = _and_a_part(tokens, after + 1)
    else:
        end = after + 1
    size = _UNITS[unit]
    return (amount + part) * size, size, end


def _amount(tokens: Sequence[_Token], at: int) -> tuple[Fraction | None, int]:
    """The amount that stands at `at`, the longest there is, and where it ends."""
    first = tokens[at] if at < len(tokens) else None
    if isinstance(first, Fraction):
        return first, at + 1
    for count in range(_MOST_WORDS, 0, -1):
        words = tokens[at : at + count]
        found = _PHRASES.get(" ".join(map(str, words))) if len(words) == count else None
        if found is not None:
            return found, at + count
    return (Fraction(1), at + 1) if first in _ARTICLES else (None, at)


def _and_a_part(tokens: Sequence[_Token], at: int) -> tuple[Fraction, int]:
    """What "and a half" or "and a quarter" at `at` adds of one unit, and where it ends."""
    for word, part in _PARTS.items():
        if tokens[at : at + 3] == ["and", "a", word]:
            return part, at + 3
    return Fraction(0), at

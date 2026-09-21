"""Value transforms: bring a requested number inside the owner's bounds before anything runs.

A clamp of policy.yaml has a `maximum` and, optionally, a higher `stated_maximum` that applies
only when the person said the number themselves. A language model that was talked into asking for
28 degrees gets 21; a person who says "twenty three" gets 23. Whether the number was said is
decided HERE, by the server, from the verbatim turn transcript. No client flag is an input.

The transcript still comes from the client. The check therefore stops a manipulated model on an
honest node, not a stolen key, which is why `stated_maximum` is a bound the owner chose too.

Reading numbers out of a transcript errs on the side of NOT finding one. Digits count in any
language and any script; number words count in English, from zero to one hundred. A phrase that
means a number outside that range ("two hundred", "one hundred and five", "5,000") counts as
nothing at all, so that a part of it is never mistaken for the whole. And two words are only ever
read as ONE number when nothing but white space or a hyphen stands between them: "twenty. Three
lamps" and "twenty and three" say twenty and three, never twenty-three.

Pure functions: no I/O, no clock, no telemetry. The policy engine emits `policy.clamped`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType

from haso_house.domain.actions import ActionKind
from haso_house.domain.decisions import ValueAdjustment
from haso_house.domain.entities import Entity
from haso_house.domain.policy_rules import NumericClamp

_TOKEN = re.compile(r"(?<![\w.,:])[-\N{MINUS SIGN}]?\d+(?:[.,]\d{1,2})?(?![.,:]?\d)|[^\W\d_]+")
"""One number written in digits, or one word.

A number may carry a sign and one or two decimals after a point or a comma. It may not start
inside a word or another number, so `23` is not found in `123`, `a23`, `1.2.23` or the time
`23:00`. Three digits after a separator could be thousands as well as decimals, so such a number
is not read at all.
"""

_MINUS_SIGN = "\N{MINUS SIGN}"

_SMALL_WORDS = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
)  # fmt: skip
_TENS_WORDS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")

_SMALL: Mapping[str, int] = MappingProxyType(
    {word: number for number, word in enumerate(_SMALL_WORDS)}
)
_TENS: Mapping[str, int] = MappingProxyType(
    {word: 20 + 10 * index for index, word in enumerate(_TENS_WORDS)}
)
_HUNDRED = "hundred"
_ONE_HUNDRED = 100.0
_HUNDRED_PHRASES = frozenset({(_HUNDRED,), ("one", _HUNDRED)})
_BEYOND = frozenset({"thousand", "million", "billion"})
_AND = "and"
_POINT = "point"
_HYPHEN = "-"
_MINUS_WORDS = frozenset({"minus", "negative"})
_LAST_DIGIT = 9
_TOLERANCE = 1e-9


def stated_by_user(value: float, transcript: str) -> bool:
    """Whether the person said the number `value` in this turn, judged from the transcript alone.

    Never raises, and never finds a number that is not in the transcript: when in doubt the
    answer is False, which only ever means the LOWER of a clamp's two maxima applies.

    Args:
        value: The number the client asked for, in the unit of the action's value.
        transcript: The verbatim words of the turn (`TurnClaims.transcript`).
    """
    asked = _finite(value)
    if asked is None:
        return False
    return any(
        math.isclose(found, asked, rel_tol=0.0, abs_tol=_TOLERANCE)
        for found in _numbers_in(transcript)
    )


def clamp_for(
    kind: ActionKind, entity: Entity, clamps: Sequence[NumericClamp]
) -> NumericClamp | None:
    """Return the clamp that bounds `kind` on `entity`, or None when the owner configured none.

    A clamp pinned to the entity (by its rename-proof reference) wins over a general one of the
    same kind; among equals the first in the document wins. None is not "unbounded": for a
    volume or a set-point the policy engine answers a missing clamp with the WITNESS tier.
    """
    applicable = [
        clamp for clamp in clamps if clamp.kind == kind and clamp.entity in (None, entity.ref)
    ]
    pinned = next((clamp for clamp in applicable if clamp.entity is not None), None)
    return pinned or next(iter(applicable), None)


def apply_clamp(
    value: float, clamp: NumericClamp, transcript: str
) -> tuple[float, ValueAdjustment | None]:
    """Bring `value` inside `clamp` and report the change, if there was one.

    The ceiling is `clamp.maximum`, or `clamp.stated_maximum` when there is one AND the server
    finds `value` in the transcript. Bounds and value are in the unit of the ACTION's value
    (percent for a volume), so clamp first and convert to service data afterwards.

    A value that is not a finite number (NaN, an infinity, an integer too large for a float, a
    flag, text) cannot be ordered against a bound. It is handed back untouched and unreported on
    purpose: the service table refuses it (`plan_service` answers None), an adjustment must never
    carry a NaN into an envelope, and a "35" that became 35.0 here would pass that refusal.

    Returns:
        The value to send, and a `ValueAdjustment` when it differs from the requested one.
    """
    requested = _finite(value)
    if requested is None:
        return value, None
    ceiling = clamp.maximum
    if clamp.stated_maximum is not None and stated_by_user(requested, transcript):
        ceiling = clamp.stated_maximum
    applied = min(max(requested, clamp.minimum), ceiling)
    if applied == requested:
        return applied, None
    return applied, ValueAdjustment(clamp.clamp_id, requested=requested, applied=applied)


def _finite(value: object) -> float | None:
    # None for whatever is not a finite number: a flag, text, NaN, an infinity, and an integer too
    # large to be a float at all. The same rule as the service table's, so that nothing the table
    # refuses can turn into a number on its way through a clamp.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _numbers_in(transcript: str) -> Iterator[float]:
    for words in _stretches(transcript.casefold()):
        for run, negative in _runs(words):
            values = _run_values(run)
            if negative and values:
                values[0] = -abs(values[0])
            yield from values


def _stretches(text: str) -> Iterator[list[str]]:
    """Yield the tokens of each stretch of text that only white space or one hyphen interrupts.

    Anything else between two tokens (a full stop, a comma, a quote, digits that are no number)
    ends the stretch. Number words are joined inside a stretch and never across two of them.
    """
    stretch: list[str] = []
    end = 0
    for match in _TOKEN.finditer(text):
        gap = text[end : match.start()]
        if stretch and gap != _HYPHEN and gap.strip():
            yield stretch
            stretch = []
        stretch.append(match.group())
        end = match.end()
    if stretch:
        yield stretch


def _is_numeric(token: str) -> bool:
    # A number written in digits ends in a decimal digit; a word never does.
    written = token[-1].isdecimal()
    return written or token in _SMALL or token in _TENS or token == _HUNDRED or token in _BEYOND


def _runs(words: Sequence[str]) -> Iterator[tuple[list[str], bool]]:
    """Yield each unbroken phrase of number tokens, and whether "minus" came right before it.

    "point" belongs to a phrase when a number follows it. "and" belongs to one only between
    "hundred" and a number, so that "one hundred and five" is read as one phrase (and dropped).
    Every other "and" ends the phrase: "twenty and three" says twenty and three.
    """
    run: list[str] = []
    negative = False
    for index, word in enumerate(words):
        followed = index + 1 < len(words) and _is_numeric(words[index + 1])
        joins = word == _POINT or (word == _AND and run[-1:] == [_HUNDRED])
        if _is_numeric(word) or (joins and followed):
            if not run:
                negative = index > 0 and words[index - 1] in _MINUS_WORDS
            run.append(word)
        elif run:
            yield run, negative
            run = []
    if run:
        yield run, negative


def _run_values(run: Sequence[str]) -> list[float]:
    """The numbers one phrase states. A phrase this module cannot read in full states none."""
    if _BEYOND.intersection(run):
        return []
    if _HUNDRED in run:
        return [_ONE_HUNDRED] if tuple(run) in _HUNDRED_PHRASES else []
    if _POINT in run:
        decimal = _spelled_decimal(run)
        return [] if decimal is None else [decimal]
    return _whole_numbers(run)


def _whole_numbers(words: Sequence[str]) -> list[float]:
    values: list[float] = []
    index = 0
    while index < len(words):
        tens = _TENS.get(words[index])
        unit = _SMALL.get(words[index + 1]) if index + 1 < len(words) else None
        if tens is not None and unit is not None and 0 < unit <= _LAST_DIGIT:
            values.append(float(tens + unit))
            index += 2
        else:
            values.append(_value_of(words[index]))
            index += 1
    return values


def _value_of(token: str) -> float:
    if token in _SMALL:
        return float(_SMALL[token])
    if token in _TENS:
        return float(_TENS[token])
    # `float` reads the decimal digits of every script, which is what makes digits work "in any
    # language" without a table per language.
    return float(token.replace(",", ".").replace(_MINUS_SIGN, "-"))


def _spelled_decimal(words: Sequence[str]) -> float | None:
    """Read "twenty one point five". Only a phrase spelled entirely in words is understood."""
    point = words.index(_POINT)
    before, after = words[:point], words[point + 1 :]
    spelled = all(word in _SMALL or word in _TENS for word in before)
    whole = _whole_numbers(before) if spelled else []
    digits = [_SMALL[word] for word in after if _SMALL.get(word, _LAST_DIGIT + 1) <= _LAST_DIGIT]
    if len(whole) != 1 or len(digits) != len(after):
        return None
    return float(f"{int(whole[0])}.{''.join(str(digit) for digit in digits)}")

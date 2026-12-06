"""British English: the words of every spoken form, and the one place they are chosen.

Numbers are said the British way ("one hundred and five", "nought point five"), a temperature
to the half degree ("twenty-one and a half degrees", "minus three degrees"), a share in "per
cent", and a time as a clock is read aloud: past the hour up to half past, to the next hour
after it, "quarter" and "half", "minutes" only when the number is not a multiple of five, and
the part of the day after it ("two minutes to seven in the morning"); twelve is "midday" or
"midnight". Another language is a module beside this one, registered in `spoken_forms.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, time
from decimal import ROUND_HALF_UP, Decimal
from types import MappingProxyType

from haso_house.domain.spoken import Wording

_ONES = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
)  # fmt: skip
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_IRREGULAR_ORDINALS: Mapping[str, str] = MappingProxyType(
    {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
     "nine": "ninth", "twelve": "twelfth"}
)  # fmt: skip
_DIGITS = ("nought", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip

_UNITS: Mapping[str, tuple[str, str, int]] = MappingProxyType(
    {
        "%": ("per cent", "per cent", 0),
        "W": ("watt", "watts", 0),
        "kW": ("kilowatt", "kilowatts", 1),
        "Wh": ("watt hour", "watt hours", 0),
        "kWh": ("kilowatt hour", "kilowatt hours", 1),
        "V": ("volt", "volts", 0),
        "A": ("amp", "amps", 1),
        "lx": ("lux", "lux", 0),
        "ppm": ("part per million", "parts per million", 0),
        "µg/m³": ("microgram per cubic metre", "micrograms per cubic metre", 0),
        "hPa": ("hectopascal", "hectopascals", 0),
        "mbar": ("millibar", "millibars", 0),
        "dB": ("decibel", "decibels", 0),
        "km/h": ("kilometre an hour", "kilometres an hour", 0),
        "mph": ("mile an hour", "miles an hour", 0),
        "m/s": ("metre a second", "metres a second", 1),
        "kn": ("knot", "knots", 0),
        "ft/s": ("foot a second", "feet a second", 0),
        "mm": ("millimetre", "millimetres", 1),
        "cm": ("centimetre", "centimetres", 0),
        "in": ("inch", "inches", 1),
        "kg": ("kilogram", "kilograms", 1),
        "L": ("litre", "litres", 1),
        "m³": ("cubic metre", "cubic metres", 1),
    }
)
"""Home Assistant's symbol: the singular, the plural, and how many decimals are said."""

_DEGREES: Mapping[str, tuple[str, int]] = MappingProxyType(
    {"°C": ("", 2), "°F": (" Fahrenheit", 1)}
)
"""A temperature's scale: what follows "degrees" (Celsius is the British default, and says
nothing), and in how many parts of a degree it is said: halves, or whole degrees."""

_A_MINUTE = 60
"""Seconds in a minute, and minutes in an hour."""
_A_DAY = 24
_HALF_PAST = 30
"""The last minute said "past" the hour; after it, the minutes are said "to" the next one."""
_MIDDAY = 12
_AFTERNOON_ENDS = 17
_EVENING_ENDS = 22
_PARTS_OF_A_DAY = (
    (_MIDDAY, "in the morning"),
    (_AFTERNOON_ENDS, "in the afternoon"),
    (_EVENING_ENDS, "in the evening"),
)
"""Before which hour each part of a day ends; later than all of them is "at night"."""
_SAID_WHOLE = range(2000, 2010)
"""Years said as one number ("two thousand and five") rather than in two halves."""
_A_CENTURY = 100
_A_HUNDRED = 100
_A_THOUSAND = 1000
_BELOW_TEN = 10
_CLOCK_STEP = 5
"""Minutes a clock is read in without the word "minutes": "five past", "twenty-five to"."""
_CLOCK_FRACTIONS: Mapping[int, str] = MappingProxyType({15: "quarter", 30: "half"})
_AFTER_ONE_HOUR: Mapping[int, str] = MappingProxyType(
    {15: "a quarter", 30: "a half", 45: "three quarters"}
)
"""An hour and a part of one: "an hour and three quarters"."""
_AFTER_HOURS: Mapping[int, str] = MappingProxyType(
    {15: "a quarter", 30: "a half", 45: "three-quarter"}
)
"""Hours and a part of one: "two and three-quarter hours"."""


def cardinal(number: int) -> str:
    """A whole number of zero or more, British style: "one thousand two hundred and fifty"."""
    if number < _A_THOUSAND:
        return _below_thousand(number)
    words: list[str] = []
    rest = number
    for size, name in ((10**9, "billion"), (10**6, "million"), (_A_THOUSAND, "thousand")):
        count, rest = divmod(rest, size)
        if count:
            words.append(f"{_below_thousand(count)} {name}")
    if rest:
        words.append(("and " if rest < _A_HUNDRED else "") + _below_thousand(rest))
    return " ".join(words)


def ordinal(number: int) -> str:
    """A whole number of one or more as an ordinal: "first", "twenty-second", "thirty-first"."""
    words = cardinal(number)
    head, _, last = words.rpartition("-") if "-" in words else ("", "", words)
    if last in _IRREGULAR_ORDINALS:
        said = _IRREGULAR_ORDINALS[last]
    elif last.endswith("y"):
        said = f"{last[:-1]}ieth"
    else:
        said = f"{last}th"
    return f"{head}-{said}" if head else said


def decimal_words(value: Decimal) -> str:
    """A number already rounded, as said: "minus three", "nought point five", "twelve point one"."""
    sign = "minus " if value < 0 else ""
    whole, _, fraction = f"{abs(value):f}".partition(".")
    fraction = fraction.rstrip("0")
    if not fraction:
        return sign + cardinal(int(whole))
    head = "nought" if int(whole) == 0 else cardinal(int(whole))
    return f"{sign}{head} point {' '.join(_DIGITS[int(digit)] for digit in fraction)}"


def _below_hundred(number: int) -> str:
    if number < len(_ONES):
        return _ONES[number]
    tens, ones = divmod(number, 10)
    return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")


def _below_thousand(number: int) -> str:
    hundreds, rest = divmod(number, 100)
    if not hundreds:
        return _below_hundred(rest)
    said = f"{_ONES[hundreds]} hundred"
    return f"{said} and {_below_hundred(rest)}" if rest else said


def _rounded(value: float, decimals: int) -> Decimal:
    """Half away from zero, from the number as written: 48.5 is 49 and 21.25 is 21.3."""
    exponent = Decimal(1).scaleb(-decimals)
    rounded = Decimal(repr(value)).quantize(exponent, rounding=ROUND_HALF_UP)
    return rounded + 0  # minus zero is zero: nothing below it is worth a "minus"


def _degrees(value: float, scale: str, parts: int) -> str:
    """A temperature in `parts` of a degree: "minus half a degree", "seven and a half degrees"."""
    rounded = _rounded(value * parts, 0) / parts
    sign = "minus " if rounded < 0 else ""
    whole = int(abs(rounded))
    half = abs(rounded) != whole
    if half and not whole:
        return f"{sign}half a degree{scale}"
    if half:
        return f"{sign}{cardinal(whole)} and a half degrees{scale}"
    return f"{sign}{cardinal(whole)} {'degree' if whole == 1 else 'degrees'}{scale}"


def _hours(hours: int) -> str:
    return "an hour" if hours == 1 else f"{cardinal(hours)} hours"


def _minutes(minutes: int) -> str:
    return "one minute" if minutes == 1 else f"{cardinal(minutes)} minutes"


def _hours_and_minutes(hours: int, minutes: int) -> str:
    """Under a day: "an hour and a half", "two and a quarter hours", "an hour and seven minutes"."""
    if not minutes:
        return _hours(hours)
    if minutes in _AFTER_ONE_HOUR and hours == 1:
        return f"an hour and {_AFTER_ONE_HOUR[minutes]}"
    if minutes in _AFTER_HOURS:
        return f"{cardinal(hours)} and {_AFTER_HOURS[minutes]} hours"
    return f"{_hours(hours)} and {_minutes(minutes)}"


class BritishEnglish(Wording):
    """The spoken forms of British English (`en-GB`)."""

    def quantity(self, value: float, unit: str) -> str | None:
        """Said in the unit's own decimals; a unit this table does not know is not said."""
        if unit in _DEGREES:
            scale, parts = _DEGREES[unit]
            return _degrees(value, scale, parts)
        if unit not in _UNITS:
            return None
        one, many, decimals = _UNITS[unit]
        rounded = _rounded(value, decimals)
        return f"{decimal_words(rounded)} {one if abs(rounded) == 1 else many}"

    def duration(self, seconds: float) -> str:
        """Seconds, then minutes, then hours and minutes, then days and hours, as a person says.

        "forty-five seconds", "an hour and a half", "two and a quarter hours", "a day and three
        hours".
        """
        whole = int(_rounded(seconds, 0))
        if whole == 0:
            return "no time at all"
        if whole < _A_MINUTE:
            return "one second" if whole == 1 else f"{cardinal(whole)} seconds"
        minutes = int(_rounded(seconds / _A_MINUTE, 0))
        if minutes < _A_MINUTE:
            return _minutes(minutes)
        if minutes < _A_MINUTE * _A_DAY:
            return _hours_and_minutes(*divmod(minutes, _A_MINUTE))
        days, hours = divmod(int(_rounded(seconds / (_A_MINUTE * _A_MINUTE), 0)), _A_DAY)
        said = "a day" if days == 1 else f"{cardinal(days)} days"
        return f"{said} and {_hours(hours)}" if hours else said

    def time_of_day(self, at: time) -> str:
        """As a clock is read: "two minutes to seven in the morning", "quarter past midnight"."""
        if at.minute == 0 and at.hour in (0, _MIDDAY):
            return "midnight" if at.hour == 0 else "midday"
        past = at.minute <= _HALF_PAST
        minutes = at.minute if past else _A_MINUTE - at.minute
        hour = at.hour if past else (at.hour + 1) % _A_DAY
        if hour == 0:
            named = "midnight"
        elif hour == _MIDDAY and not past:  # "ten to midday", but "ten past twelve"
            named = "midday"
        else:
            named = cardinal(hour % _MIDDAY or _MIDDAY)
        if minutes == 0:
            said = f"{named} o'clock"
        else:
            words = _CLOCK_FRACTIONS.get(minutes)
            if words is None:
                said_bare = minutes % _CLOCK_STEP == 0
                words = cardinal(minutes) if said_bare else _minutes(minutes)
            said = f"{words} {'past' if past else 'to'} {named}"
        if named in ("midnight", "midday"):
            return said
        return f"{said} {_part_of_day(at.hour)}"

    def day(self, day: date, today: date) -> str:
        """Today, yesterday or tomorrow by that word, any other by its weekday and date.

        "Sunday the sixth of December", and the year when it is not this one: "Friday the first
        of January twenty twenty-seven".
        """
        relative = {0: "today", -1: "yesterday", 1: "tomorrow"}.get((day - today).days)
        if relative is not None:
            return relative
        said = f"{_WEEKDAYS[day.weekday()]} the {ordinal(day.day)} of {_MONTHS[day.month - 1]}"
        return said if day.year == today.year else f"{said} {_year(day.year)}"

    def moment(self, day: str, at: str) -> str:
        """The day, then "at" and the time: "today at ten past twelve in the afternoon"."""
        return f"{day} at {at}"


def _part_of_day(hour: int) -> str:
    return next((part for ends, part in _PARTS_OF_A_DAY if hour < ends), "at night")


def _year(year: int) -> str:
    """A year as said: "twenty twenty-six", "two thousand and five", "nineteen oh five"."""
    if year in _SAID_WHOLE:
        return cardinal(year)
    century, rest = divmod(year, _A_CENTURY)
    if rest == 0:
        return f"{cardinal(century)} hundred"
    return f"{cardinal(century)} {'oh ' if rest < _BELOW_TEN else ''}{cardinal(rest)}"


BRITISH_ENGLISH = BritishEnglish()
"""The one instance: it holds no state."""

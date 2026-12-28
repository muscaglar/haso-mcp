"""`SpokenForms`: which values of a tool result get words, in which language and time zone.

The use cases hand this object a value and the unit or the moment it is of, and get the words
back, or None when there is nothing to say: spoken forms switched off, a unit the language does
not know, a number out of range, or a time while the house's time zone is unknown. What the words
ARE is the wording's business (`spoken_en_gb.py`); this module decides only WHEN to ask for them,
and reads a state's text (a number, a timestamp, a date, a time of day) into what it is.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, tzinfo
from types import MappingProxyType

from haso_house.domain.ids import JsonValue
from haso_house.domain.spoken import SpokenConfig, SpokenLanguage, Wording
from haso_house.domain.spoken_en_gb import BRITISH_ENGLISH

WORDINGS: Mapping[SpokenLanguage, Wording] = MappingProxyType(
    {SpokenLanguage.EN_GB: BRITISH_ENGLISH}
)
"""Every language's wording: a new one is a module beside `spoken_en_gb.py`, and a line here."""

SPOKEN_FIELD = "spoken"
"""The key of the object, beside the values, that holds their words."""

MAX_SPOKEN_NUMBER = 1e9
"""Beyond a billion a reading is no quantity a person is told about: it is not worded."""

_DURATION_UNITS: Mapping[str, int] = MappingProxyType({"s": 1, "min": 60, "h": 3600, "d": 86400})
"""Home Assistant's symbols for a length of time, in seconds: said as a duration."""

_MAX_TEXT = 40
"""The longest state text read as a moment; anything longer is not one."""


def _finite(text: str) -> float | None:
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) and abs(number) < MAX_SPOKEN_NUMBER else None


@dataclass(frozen=True, slots=True)
class SpokenForms:
    """The wording in force and the house's time zone; `SpokenForms()` says nothing at all.

    Every method returns None rather than words it cannot stand behind: without a `zone` no time
    or date is said, since a time said in the wrong zone is worse than none.
    """

    wording: Wording | None = None
    zone: tzinfo | None = None

    @classmethod
    def of(cls, config: SpokenConfig, zone: tzinfo | None) -> SpokenForms:
        """The forms policy.yaml asked for, in `zone` (the house's, or None when unknown)."""
        if config.language is None:
            return cls()
        return cls(WORDINGS[config.language], zone)

    def in_zone(self, zone: tzinfo) -> SpokenForms:
        """The same wording, its times and dates said in `zone` (a calendar's own, say)."""
        return self if self.wording is None else replace(self, zone=zone)

    def quantity(self, value: float | None, unit: str | None) -> str | None:
        """`value` in `unit`, or a length of time in a unit of time; None for no unit."""
        if self.wording is None or value is None or unit is None:
            return None
        if not math.isfinite(value) or abs(value) >= MAX_SPOKEN_NUMBER:
            return None
        if unit in _DURATION_UNITS:
            return self.duration(value * _DURATION_UNITS[unit])
        return self.wording.quantity(value, unit)

    def duration(self, seconds: float | None) -> str | None:
        """A length of time of zero seconds or more."""
        if self.wording is None or seconds is None or not 0 <= seconds < MAX_SPOKEN_NUMBER:
            return None
        return self.wording.duration(seconds)

    def moment(self, at: datetime | None, now: datetime) -> str | None:
        """A moment as the house's clock and calendar show it; a naive one is the house's own."""
        if self.wording is None or self.zone is None or at is None:
            return None
        local = at.replace(tzinfo=self.zone) if at.tzinfo is None else at.astimezone(self.zone)
        today = now.astimezone(self.zone).date()
        said = self.wording.day(local.date(), today)
        return self.wording.moment(said, self.wording.time_of_day(local.time()))

    def until(self, end: datetime, now: datetime) -> str | None:
        """When something that runs from `now` ends, to follow "until"; both moments are zoned.

        The time alone when that is today, or the midnight that ends today: "until midnight",
        which "tomorrow at midnight" would put a day later. Else the day too.
        """
        if self.wording is None or self.zone is None:
            return None
        local, today = end.astimezone(self.zone), now.astimezone(self.zone).date()
        last = local.replace(second=0, microsecond=0) - timedelta(minutes=1)
        if last.date() == today:
            return self.wording.time_of_day(local.time())
        return self.moment(end, now)

    def day(self, at: date | None, now: datetime) -> str | None:
        """A day of the house's calendar; a datetime is taken as the day it is in the house."""
        if self.wording is None or self.zone is None or at is None:
            return None
        if isinstance(at, datetime):
            at = at.astimezone(self.zone).date() if at.tzinfo else at.date()
        return self.wording.day(at, now.astimezone(self.zone).date())

    def time_of_day(self, at: time | None) -> str | None:
        """A time on the clock with no day, as Home Assistant keeps an alarm time."""
        if self.wording is None or at is None:
            return None
        return self.wording.time_of_day(at)

    def reading(self, state: str | None, unit: str | None, now: datetime) -> str | None:
        """What a state's text says: a number in its unit, or a moment, a day, a time of day.

        A number without a unit is not worded: it says nothing a model could get wrong, and a
        unit this language does not know is not guessed at.
        """
        if self.wording is None or state is None:
            return None
        number = _finite(state)
        if number is not None or unit is not None:
            return self.quantity(number, unit)
        return self.when(state, now)

    def when(self, text: str, now: datetime) -> str | None:
        """The words of an ISO text: a date, a date and time, or a time of day; None otherwise."""
        if len(text) > _MAX_TEXT or not any(character.isdigit() for character in text):
            return None
        try:
            if ":" not in text:
                return self.day(date.fromisoformat(text), now)
            if "-" not in text[:8]:
                return self.time_of_day(time.fromisoformat(text))
            return self.moment(datetime.fromisoformat(text), now)
        except (ValueError, OverflowError):
            return None


SPOKEN_OFF = SpokenForms()
"""No spoken form at all: `spoken: {language: none}`, and what a test builds by default."""


def with_spoken(row: dict[str, JsonValue], words: Mapping[str, str | None]) -> dict[str, JsonValue]:
    """`row`, with `spoken` holding the words of those of its fields that have any.

    The values are left exactly as they were; with no words at all the row is returned as it came,
    so a client that knows nothing of spoken forms sees the same object it always did.
    """
    said: dict[str, JsonValue] = {name: text for name, text in words.items() if text is not None}
    return row | {SPOKEN_FIELD: said} if said else row

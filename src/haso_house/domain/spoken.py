"""Spoken forms: the words a voice model reads out beside a reading, a duration or a time.

A language model told `06:58` says "seven minutes to seven", and one told `21.5 °C` may say
"twenty-one point five C". A tool result therefore keeps every value exactly as it was and adds
`spoken` beside it: an object from the NAME of a field next to it to that value in words, which a
model reads out as given. This module knows no language: it says which languages there are
(`SpokenLanguage`), what policy.yaml chose (`SpokenConfig`), and what a language must be able to
word (`Wording`). The words of each language live in a module of their own, `spoken_en_gb.py` for
British English; `spoken_forms.py` picks one and applies it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, time
from enum import StrEnum

from haso_house.domain.errors import InvalidValueError

NO_SPOKEN_LANGUAGE = "none"
"""policy.yaml's `spoken.language` that switches every spoken form off."""


class SpokenLanguage(StrEnum):
    """The languages a spoken form can be worded in; the wire value is a BCP 47 tag."""

    EN_GB = "en-GB"


@dataclass(frozen=True, slots=True)
class SpokenConfig:
    """policy.yaml's `spoken` key: the language of the spoken forms, and the house's time zone.

    `language` None (`language: none`) switches every spoken form off. `timezone` is the IANA zone
    a time or a date is said in; None leaves it to the `weather` key's zone, and with neither no
    time or date is given a spoken form (a time said in the wrong zone is worse than none).

    Raises:
        InvalidValueError: A blank time zone name.
    """

    language: SpokenLanguage | None = SpokenLanguage.EN_GB
    timezone: str | None = None

    def __post_init__(self) -> None:
        if self.timezone is not None and not self.timezone.strip():
            raise InvalidValueError("a time zone is an IANA name")


class Wording(ABC):
    """What one language says for a reading, a duration, a time of day and a day.

    Each method takes a value that is already in range and in the house's time zone, and
    returns the words a person of that language would say for it. Rounding is the wording's
    choice, because it is what is SAID: a temperature to the half degree, a time to the minute.
    """

    @abstractmethod
    def quantity(self, value: float, unit: str) -> str | None:
        """`value` in `unit`, Home Assistant's symbol (`°C`); None for a unit it cannot say."""

    @abstractmethod
    def duration(self, seconds: float) -> str:
        """A length of time of at least zero seconds."""

    @abstractmethod
    def time_of_day(self, at: time) -> str:
        """A time on the clock, seconds left out, as the clock shows it."""

    @abstractmethod
    def day(self, day: date, today: date) -> str:
        """A day, said by its relation to `today` where it has one ("tomorrow")."""

    @abstractmethod
    def moment(self, day: str, at: str) -> str:
        """A day and a time on it, each already in words: "today at ten past midday"."""

"""Routines and their names: which one a WHOLE sentence means, and how the two are compared.

A `Routine` is one script the owner declared in policy.yaml. `RoutineNames` is the ONE place that
decides which of them a sentence names; the fast path, `policy_explain` and the names an agent
scene may not take all ask it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from haso_house.domain.calls import EntryPoint, door_refusal
from haso_house.domain.clients import Client
from haso_house.domain.entities import EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import RoutineId

MAX_ROUTINES = 40
"""The most routines one policy declares. `run_routine` names every one of them to a model, so
its description, schema included, stays under the length docs/CONTRACTS.md section 3.1 promises
even with the longest ids and `about` lines."""

MAX_ROUTINE_ABOUT_LENGTH = 100
"""The most characters of a routine's `about`, the line `run_routine` shows beside its id, and of
its `ask`, the question a person hears before every run."""

MAX_ROUTINE_PHRASES = 8
"""The most `phrases` one routine has: sentences that name it, besides its id said as words."""

MAX_ROUTINE_PHRASE_LENGTH = 60
"""The most characters of one phrase."""

_ID_JOINS = re.compile(r"[_.+-]+")
"""What joins the words of a routine id: each run of them is said as one space."""


def is_one_line(text: str, most: int) -> bool:
    """Whether `text` is ONE printable line of 1 to `most` characters, in any script.

    Every character is printable as `str.isprintable` has it (a letter, mark, number, punctuation
    mark or symbol) or a space of any width (a no-break space, an ideographic one). Nothing else:
    no line break of any kind, no tab or other control character, no format character (a
    zero-width joiner, a direction mark) and no private-use, surrogate or unassigned code point.
    """
    return 0 < len(text) <= most and all(
        char.isprintable() or unicodedata.category(char) == "Zs" for char in text
    )


def is_routine_phrase(text: str) -> bool:
    """Whether `text` may be one of a routine's `phrases`.

    ONE printable line (`is_one_line`) of 1 to `MAX_ROUTINE_PHRASE_LENGTH` characters that holds
    a letter or a digit, so that something is left of it once `routine_key` has dropped the rest.
    """
    return is_one_line(text, MAX_ROUTINE_PHRASE_LENGTH) and any(char.isalnum() for char in text)


def is_routine_question(text: str) -> bool:
    """Whether `text` may be a routine's `ask`: a line as an `about` is, with a word in it.

    ONE printable line (`is_one_line`) of 1 to `MAX_ROUTINE_ABOUT_LENGTH` characters that holds
    a letter or a digit. A client puts it to a person, and of spaces or punctuation alone it has
    nothing to say: the routine could then never run.
    """
    return is_one_line(text, MAX_ROUTINE_ABOUT_LENGTH) and any(char.isalnum() for char in text)


def routine_key(text: str) -> str:
    """What is compared when a sentence names a routine: `text` near enough to how it sounds.

    In this order: Unicode NFKC, case folded, U+2019 read as `'`, then every punctuation mark
    but `'` dropped and every space with it. "Goodnight.", "Good night!" and the id
    `good_night` said as words all leave `goodnight`. Punctuation and spaces alone leave nothing.
    """
    normal = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'")
    return "".join(char for char in normal if not (char.isspace() or _is_punctuation(char)))


def _is_punctuation(char: str) -> bool:
    """Whether `char` is a punctuation mark (Unicode's categories P) other than `'`."""
    return char != "'" and unicodedata.category(char)[0] == "P"


@dataclass(frozen=True, slots=True)
class Routine:
    """A named whole-house routine: one audited script, by rename-proof reference.

    `key_alone` is True only for a routine that is safe with no witness; the default is WITNESS.
    `about` is the owner's own line on what the routine does: the description of `run_routine`
    shows it beside the id, and nothing else of the routine. `phrases` are sentences that name it
    on the fast path, besides its id said as words (`RoutineNames`). `ask` is the owner's question
    before EVERY run: it adds a confirmation in those words, and lowers no tier.

    Raises:
        InvalidValueError: An `about` that is not one printable line of at most
            `MAX_ROUTINE_ABOUT_LENGTH` characters, an `ask` that is not `is_routine_question`,
            more than `MAX_ROUTINE_PHRASES` phrases, or a phrase that is not `is_routine_phrase`.
    """

    routine_id: RoutineId
    script: EntityRef
    say: str
    key_alone: bool = False
    about: str | None = None
    phrases: tuple[str, ...] = ()
    ask: str | None = None

    def __post_init__(self) -> None:
        if self.about is not None and not is_one_line(self.about, MAX_ROUTINE_ABOUT_LENGTH):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: about must be one printable line of at most "
                f"{MAX_ROUTINE_ABOUT_LENGTH} characters"
            )
        if self.ask is not None and not is_routine_question(self.ask):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: ask must be one printable line of at most "
                f"{MAX_ROUTINE_ABOUT_LENGTH} characters with a letter or a digit"
            )
        phrases = self.phrases
        if len(phrases) > MAX_ROUTINE_PHRASES or not all(map(is_routine_phrase, phrases)):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: at most {MAX_ROUTINE_PHRASES} phrases, each one "
                f"printable line of at most {MAX_ROUTINE_PHRASE_LENGTH} characters with a letter "
                "or a digit"
            )

    @property
    def words(self) -> str:
        """Its id as it is said: each run of `_ . + -` a space (`welcome_home`: "welcome home")."""
        return " ".join(_ID_JOINS.sub(" ", self.routine_id).split())

    @property
    def names(self) -> tuple[str, ...]:
        """Every sentence that names it, as written: its id's `words`, then its `phrases`."""
        return (self.words, *self.phrases)


@dataclass(frozen=True, slots=True)
class NamedRoutine:
    """The routine a sentence names."""

    routine: Routine


@dataclass(frozen=True, slots=True)
class RoutineNames:
    """Which routine a sentence names WHOLE: by its id said as words, or by one of its phrases.

    A sentence and a name are compared by `routine_key`, so "Goodnight." names `good_night`. A
    sentence that names nothing as it was said is compared once more without its polite words
    ("Good night, please"); a name is compared as it was declared.
    Build it with `RoutineNames.of`, which refuses a name two routines share; the plain
    constructor checks nothing.
    """

    by_key: Mapping[str, Routine]

    @classmethod
    def of(cls, routines: Iterable[Routine]) -> RoutineNames:
        """Index `routines` by every name. One that leaves no key (an id of `_ . + -`) names none.

        Raises:
            InvalidValueError: Two routines share a name once keyed: a sentence would name both.
        """
        by_key: dict[str, Routine] = {}
        for routine in routines:
            for key in filter(None, map(routine_key, routine.names)):
                if by_key.setdefault(key, routine).routine_id != routine.routine_id:
                    raise InvalidValueError(
                        f"routine {routine.routine_id!r} is named as another routine is"
                    )
        return cls(MappingProxyType(by_key))

    def named(self, sentence: str, client: Client) -> NamedRoutine | None:
        """The routine `sentence` names, when there is one for `client`; None otherwise.

        For a client the door of `run_routine` turns away, no sentence names a routine, and none
        names one outside its own list (`Client.may_run`): it goes on as any other sentence does.
        """
        if door_refusal(client, EntryPoint.RUN_ROUTINE) is not None:
            return None
        meant = self._meanings(sentence)
        return next((each for each in meant if client.may_run(each.routine.routine_id)), None)

    def anybodys(self, sentence: str) -> NamedRoutine | None:
        """The routine `sentence` names, whoever says it: what is taken, and what was left out."""
        return next(self._meanings(sentence), None)

    def _meanings(self, sentence: str) -> Iterator[NamedRoutine]:
        """What `sentence` names, first as it was said and then without its polite words."""
        for said in (sentence, _without_politeness(sentence)):
            routine = self.by_key.get(routine_key(said))
            if routine is not None:
                yield NamedRoutine(routine)


_PLEASE = ("please",)
_ASKING = (("can", "you"), ("could", "you"), ("would", "you"))
_POLITE_STARTS: tuple[tuple[str, ...], ...] = (
    *(_PLEASE + asking for asking in _ASKING),
    *(asking + _PLEASE for asking in _ASKING),
    *_ASKING,
    _PLEASE,
)
"""What a person may put before a request and mean the same by it; the longest come first."""


def _without_politeness(sentence: str) -> str:
    """`sentence` less the polite words at its two ends: whole words, whatever hangs on them.

    Home Assistant's recogniser skips the same words. Were they not left out here, "good night"
    would be a routine and "good night, please" another command, or none. Nothing in between is
    touched, and no other word is dropped.
    """
    words = [word for word in sentence.split() if routine_key(word)]
    said = tuple(routine_key(word) for word in words)
    start = next((len(polite) for polite in _POLITE_STARTS if _begins(said, polite)), 0)
    end = len(words) - (said[start:][-1:] == _PLEASE)
    return " ".join(words[start:end])


def _begins(words: Sequence[str], with_words: Sequence[str]) -> bool:
    return words[: len(with_words)] == with_words

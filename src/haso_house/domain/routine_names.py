"""Routines and their names: which one a WHOLE sentence means, for how long, and how they compare.

A `Routine` is one script the owner declared in policy.yaml, and `RoutineLength` the length of
time one takes. `RoutineNames` is the ONE place that decides which routine a sentence names; the
fast path, `policy_explain` and the names an agent scene may not take all ask it.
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
from haso_house.domain.lengths import MAX_ROUTINE_MINUTES, minutes_of, said_length

MAX_ROUTINES = 42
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

MAX_TIMED_ROUTINES = 4
"""The most routines of one policy that take a length: `run_routine` shows the limits of each."""

LENGTH_MARK, UNTIL_MARK = "{length}", "{until}"
"""What stands for the length in a timed phrase and in a `length.say`, and for its end there."""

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


def is_timed_phrase(text: str) -> bool:
    """Whether `text` may be one of a `length`'s phrases: "turn off the fountain for {length}".

    A line as every phrase is (`is_routine_phrase`), with `{length}` in it exactly once, a letter
    or a digit beside that, and no other brace: a mark misspelt would never be a length.
    """
    before, mark, after = text.partition(LENGTH_MARK)
    beside = before + after
    return bool(mark) and is_routine_phrase(text) and is_routine_phrase(beside) and _plain(beside)


def is_length_reply(text: str) -> bool:
    """Whether `text` may be a `length`'s `say`: no brace but those of `{until}` and `{length}`."""
    return bool(text) and _plain(text.replace(UNTIL_MARK, "").replace(LENGTH_MARK, ""))


def _plain(text: str) -> bool:
    return not {"{", "}"} & set(text)


@dataclass(frozen=True, slots=True)
class RoutineLength:
    """The length of time a routine takes when one is said: never required, always whole minutes.

    `least` and `most` are the owner's limits; a length outside them is refused in words and
    never bent to fit. `say` follows a run WITH a length, in the place of the routine's own;
    `phrases` are sentences that name the routine and hold the length.

    Raises:
        InvalidValueError: Limits that are not 1 <= `least` <= `most` <= `MAX_ROUTINE_MINUTES`,
            more than `MAX_ROUTINE_PHRASES` phrases, one that is not `is_timed_phrase`, or a
            `say` that is not `is_length_reply`.
    """

    least: int
    most: int
    say: str
    phrases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not 1 <= self.least <= self.most <= MAX_ROUTINE_MINUTES:
            raise InvalidValueError(f"a length has limits of 1 to {MAX_ROUTINE_MINUTES} minutes")
        if len(self.phrases) > MAX_ROUTINE_PHRASES or not all(map(is_timed_phrase, self.phrases)):
            raise InvalidValueError(
                f"a length has at most {MAX_ROUTINE_PHRASES} phrases, each with {LENGTH_MARK} once"
            )
        if not is_length_reply(self.say):
            raise InvalidValueError(f"the say of a length holds {UNTIL_MARK} or {LENGTH_MARK}")

    @property
    def says_until(self) -> bool:
        """Whether its `say` names the END, for which the house's time zone must be known."""
        return UNTIL_MARK in self.say

    @property
    def limits(self) -> str:
        """The limits as a person hears them: "between fifteen minutes and a day"."""
        least, most = said_length(self.least), said_length(self.most)
        return f"{least} only" if self.least == self.most else f"between {least} and {most}"

    def allows(self, minutes: int) -> bool:
        """Whether `minutes` lies within its limits."""
        return self.least <= minutes <= self.most

    def reply(self, minutes: int, until: str | None) -> str | None:
        """What is said after a run of `minutes`; None when it names an end nobody can say."""
        if self.says_until and until is None:
            return None
        said = self.say.replace(LENGTH_MARK, said_length(minutes))
        return said.replace(UNTIL_MARK, until or "")


@dataclass(frozen=True, slots=True)
class Routine:
    """A named whole-house routine: one audited script, by rename-proof reference.

    `key_alone` is True only for a routine that is safe with no witness; the default is WITNESS.
    `about` is the owner's own line on what the routine does: the description of `run_routine`
    shows it beside the id, and nothing else of the routine. `phrases` are sentences that name it
    on the fast path, besides its id said as words (`RoutineNames`). `ask` is the owner's question
    before EVERY run: it adds a confirmation in those words, and lowers no tier. `length` is there
    for a routine that takes a length of time; its script gets the minutes, and none when none
    were said.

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
    length: RoutineLength | None = None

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
        """Every sentence that names it, as written: its id's `words`, then its `phrases`.

        Those of its `length` are not among them: they name it only with a length in them.
        """
        return (self.words, *self.phrases)


@dataclass(frozen=True, slots=True)
class NamedRoutine:
    """The routine a sentence names, and the minutes it says: None when it says no length.

    The minutes are what was SAID, whatever the routine takes: too many are refused in words.
    """

    routine: Routine
    minutes: int | None = None


@dataclass(frozen=True, slots=True)
class TimedName:
    """One timed phrase of `routine`, keyed: what stands `before` the length and `after` it."""

    routine: Routine
    before: str
    after: str

    @classmethod
    def of(cls, routine: Routine, phrase: str) -> TimedName:
        """`phrase` of `routine`, parted at its `{length}`."""
        before, _, after = phrase.partition(LENGTH_MARK)
        return cls(routine, routine_key(before), routine_key(after))

    def minutes_in(self, sentence: str) -> int | None:
        """The length `sentence` says in its place; None when this phrase does not take it.

        The words around the length are compared as every name is. The length is read from the
        words as they were SAID: `routine_key` would make 15 hours of "1.5 hours".
        """
        said = [(key, word) for word in sentence.split() if (key := routine_key(word))]
        keys = [key for key, _ in said]
        start = _words_of(self.before, keys)
        after = _words_of(self.after[::-1], [key[::-1] for key in reversed(keys)])
        if start is None or after is None:
            return None
        return minutes_of(" ".join(word for _, word in said[start : len(said) - after]))


def _words_of(name: str, keys: Iterable[str]) -> int | None:
    """How many of `keys`, from the first one, are `name` said as words; None when none are."""
    left, count = name, 0
    for key in keys:
        if not left or not left.startswith(key):
            break
        left, count = left[len(key) :], count + 1
    return None if left else count


@dataclass(frozen=True, slots=True)
class RoutineNames:
    """Which routine a sentence names WHOLE: by its id said as words, or by one of its phrases.

    A sentence and a name are compared by `routine_key`, so "Goodnight." names `good_night`. A
    sentence that names nothing as it was said is compared once more without its polite words
    ("Good night, please"); a name is compared as it was declared.
    A routine that takes a length is also named by a sentence with one in it ("turn off the
    fountain for six hours"); a plain name is looked for first.
    Build it with `RoutineNames.of`, which refuses a name two routines share; the plain
    constructor checks nothing.
    """

    by_key: Mapping[str, Routine]
    timed: tuple[TimedName, ...] = ()

    @classmethod
    def of(cls, routines: Iterable[Routine]) -> RoutineNames:
        """Index `routines` by every name. One that leaves no key (an id of `_ . + -`) names none.

        Raises:
            InvalidValueError: One sentence would mean two things (`shared_name`).
        """
        declared = tuple(routines)
        shared = shared_name(declared)
        if shared is not None:
            raise InvalidValueError(f"{shared[0]} is said as {shared[1]} is")
        by_key: dict[str, Routine] = {}
        for routine in declared:
            for key in filter(None, map(routine_key, routine.names)):
                by_key.setdefault(key, routine)
        timed = tuple(name for _, name, _ in _timed_names(declared))
        return cls(MappingProxyType(by_key), timed)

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
            for name in self.timed:
                minutes = name.minutes_in(said)
                if minutes is not None:
                    yield NamedRoutine(name.routine, minutes)


def shared_name(routines: Sequence[Routine]) -> tuple[str, str] | None:
    """The first name one sentence would mean two things by, and the earlier one it repeats.

    Both as their places in policy.yaml (`routines[1].length.phrases[0]`), which quote nothing.
    Two routines share a name when a plain name or a timed phrase of one is said as one of the
    other. Within ONE routine a repeat is only redundant, but a plain phrase that its own timed
    phrase takes is refused too, polite words or not: found first, it would drop the length said.
    """
    plain: dict[str, tuple[int, str]] = {}
    names: list[tuple[str, str]] = []
    for index, routine in enumerate(routines):
        fields = [".id", *(f".phrases[{n}]" for n in range(len(routine.phrases)))]
        for field, name in zip(fields, routine.names, strict=True):
            where, key = f"routines[{index}]{field}", routine_key(name)
            first, earlier = plain.setdefault(key, (index, where))
            if key and first != index:
                return where, earlier
            names.append((where, name))
    before: list[tuple[str, TimedName, str]] = []
    for where, timed, phrase in _timed_names(routines):
        for earlier, name in names:
            said = (name, _without_politeness(name))
            if any(timed.minutes_in(each) is not None for each in said):
                return where, earlier
        for earlier, other, text in before:
            if other.routine is not timed.routine and _overlap(timed, phrase, other, text):
                return where, earlier
        before.append((where, timed, phrase))
    return None


def _timed_names(routines: Sequence[Routine]) -> list[tuple[str, TimedName, str]]:
    """Every timed phrase of `routines`: its place in policy.yaml, itself keyed, and its text."""
    return [
        (f"routines[{index}].length.phrases[{n}]", TimedName.of(routine, phrase), phrase)
        for index, routine in enumerate(routines)
        if routine.length is not None
        for n, phrase in enumerate(routine.length.phrases)
    ]


_SAMPLE_LENGTHS = ("an hour", "half an hour", "half hour", "30 minutes", "two days", "next hour")
"""What two timed phrases are tried with. "For {length}" takes all that "for the next {length}"
does; it meets "for the {length}" only in "the next hour", "for a {length}" in "a half hour"."""


def _overlap(one: TimedName, text: str, other: TimedName, other_text: str) -> bool:
    """Whether some sentence is said by both phrases, tried with a few lengths in each."""
    return (one.before, one.after) == (other.before, other.after) or any(
        other.minutes_in(text.replace(LENGTH_MARK, length)) is not None
        or one.minutes_in(other_text.replace(LENGTH_MARK, length)) is not None
        for length in _SAMPLE_LENGTHS
    )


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

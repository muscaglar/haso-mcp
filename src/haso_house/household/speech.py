"""`say_in_room` of the household mount: one line said in another room, by the owner's script.

household.yaml's `speech` names the ONE Home Assistant script that says it, and the rooms it may
be said in; the script decides which speaker, which voice and how loud. A caller picks a room by
the owner's name for it and hands one clean line. The script is started with those two variables
and not waited for, so the answer says the house was asked, never that anybody heard. Neither the
room nor the words reach a log line or the audit trail.

This source has no port of its own: its double is the in-memory house behind a `FakeHaLink`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import asdict
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from haso_house.domain import (
    MAX_ROOM_NAME_LENGTH,
    SCRIPT_DOMAIN,
    CallContext,
    ConfirmationRound,
    EntityRef,
    EntryPoint,
    InvalidValueError,
    JsonValue,
    ReasonCode,
    SayInRoomRequest,
    ToolEnvelope,
    ToolOutcome,
    as_drawn,
    spoken_line,
)
from haso_house.ha import SpeechHa
from haso_house.household.asking import FIRST_ROUND, Write, speech_question
from haso_house.household.service import HouseholdDesk
from haso_house.ports import HouseError, HouseNotSyncedError, LogEvent

MAX_SPEECH_ROOMS = 12
MAX_NEVER_SAID = 20
_LEAST_LETTERS = 3  # one or two would be found in every other sentence
_NOT_ALOUD = "I can't say that aloud. It could wake a speaker."


def _only_in(names: Sequence[str]) -> str:
    """The answer to a room household.yaml does not list: the rooms it does, as spelled there.

    They are the owner's words, safe to say aloud; a voice client speaks a write's refusal as is.
    """
    *first, last = (f"the {name}" for name in names)
    listed = f"{', '.join(first)} or {last}" if first else last
    return f"I can only speak in {listed}."


def _a_script(ref: EntityRef) -> EntityRef:
    if ref.domain != SCRIPT_DOMAIN:
        raise ValueError("must be an entity of the domain script")
    return ref


def _one_line(name: str) -> str:
    try:
        clean = spoken_line(name)
    except InvalidValueError:
        clean = None
    if clean != name:  # the script is handed the name exactly as it is written
        raise ValueError("must be one printable line with at most one space at a time")
    return name


def _folded(text: str) -> str:
    """`text` as two spellings are compared: no case, no accent, full-width letters as plain.

    Nor what nobody sees: a voice may read a word with an invisible letter in it as the word.
    """
    apart = unicodedata.normalize("NFKD", as_drawn(text))
    return "".join(each for each in apart if not unicodedata.combining(each)).casefold()


def _letters(text: str) -> str:
    return "".join(each for each in _folded(text) if each.isalnum())


def _enough_letters(phrase: str) -> str:
    if len(_letters(phrase)) < _LEAST_LETTERS:
        raise ValueError(f"must hold at least {_LEAST_LETTERS} letters or digits")
    return phrase


class _Shape(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, str_strip_whitespace=True, str_min_length=1
    )


class SpeechRoom(_Shape):
    """One room a sentence may be said in, under the name the owner's script is handed."""

    name: Annotated[str, Field(max_length=MAX_ROOM_NAME_LENGTH), AfterValidator(_one_line)]


class SpeechConfig(_Shape):
    """The ONE script `say_in_room` starts, and the ONLY rooms it can have a sentence said in."""

    script: Annotated[EntityRef, AfterValidator(_a_script)]
    rooms: Annotated[tuple[SpeechRoom, ...], Field(min_length=1, max_length=MAX_SPEECH_ROOMS)]
    never_say: Annotated[
        tuple[
            Annotated[
                str,
                Field(max_length=MAX_ROOM_NAME_LENGTH),
                AfterValidator(_one_line),
                AfterValidator(_enough_letters),
            ],
            ...,
        ],
        Field(max_length=MAX_NEVER_SAID),
    ] = ()

    @model_validator(mode="after")
    def _no_two_rooms_share_a_name(self) -> SpeechConfig:
        if len({name.casefold() for name in self.names}) != len(self.rooms):
            raise ValueError("two rooms have the same name, ignoring case")
        return self

    @property
    def names(self) -> tuple[str, ...]:
        """The owner's names of the rooms, as written, in the order of the document."""
        return tuple(room.name for room in self.rooms)

    def room_named(self, asked: str) -> str | None:
        """The name a caller's word matches WHOLE, ignoring case and outer spaces; else None."""
        wanted = asked.strip().casefold()
        return next((name for name in self.names if name.casefold() == wanted), None)

    def may_be_said(self, text: str) -> bool:
        """Whether `text` holds none of `never_say`, from the start of a word, however spaced."""
        said = _folded(text)
        return not any(
            re.search(r"(?<![^\W_])" + r"[\W_]*".join(_letters(phrase)), said)
            for phrase in self.never_say
        )


class SpeechService:
    """Implements `SpeechUseCase`. Every call runs inside `HouseholdDesk.serve`, as a write."""

    def __init__(self, desk: HouseholdDesk, ha: SpeechHa, config: SpeechConfig) -> None:
        self._desk = desk
        self._ha = ha
        self._config = config
        self._unknown_room = _only_in(config.names)

    @property
    def rooms(self) -> tuple[str, ...]:
        """The rooms household.yaml names, as it spells them."""
        return self._config.names

    async def say_in_room(
        self,
        ctx: CallContext,
        request: SayInRoomRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolOutcome:
        """Start the script for one configured room, in an untainted session only.

        The audit record holds neither the room nor the words: no `text` is handed to it.
        """
        room = self._ready(request)

        async def question() -> str | ToolEnvelope:
            if isinstance(room, ToolEnvelope):
                return room
            try:
                self._ha.check()
            except HouseError as error:
                return _not_said(error, room)
            return speech_question(request.text, room)

        async def speak() -> ToolEnvelope:
            if isinstance(room, ToolEnvelope):
                return room
            try:
                await self._ha.speak(room, request.text)
            except HouseError as error:
                return _not_said(error, room)
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_SPEECH_STARTED)
            return ToolEnvelope.ok(say=f"Said it in the {room}.")

        write = Write(EntryPoint.SAY_IN_ROOM, asdict(request), question)
        return await self._desk.write(ctx, write, speak, confirmation)

    def _ready(self, request: SayInRoomRequest) -> str | ToolEnvelope:
        """The room as household.yaml spells it, or why nothing can be said there."""
        room = self._config.room_named(request.room)
        if room is None:
            rooms: list[JsonValue] = list(self._config.names)
            return ToolEnvelope.because(
                ReasonCode.INVALID_ARGUMENTS, say=self._unknown_room, detail={"rooms": rooms}
            )
        if not self._config.may_be_said(request.text):  # nor does the answer say the word
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS, say=_NOT_ALOUD)
        return room


def _not_said(error: HouseError, room: str) -> ToolEnvelope:
    """The answer when the script was not started, or nobody knows whether it was."""
    if isinstance(error, HouseNotSyncedError):
        return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
    if error.maybe_done:  # told that it was not, somebody has it said twice
        say = f"I'm not sure that it was said in the {room}."
        return ToolEnvelope.because(ReasonCode.SOME_CALLS_FAILED, say=say)
    return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)  # down, refused, or no one script

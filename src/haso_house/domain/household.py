"""The household mount's vocabulary: agenda ranges, calendar events, notes, to-do items, limits.

Everything a household read returns is third-party text, whoever wrote it and whenever.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import ClassVar, cast

from haso_house.domain.errors import InvalidValueError

MAX_AGENDA_EVENTS = 20
MAX_EVENT_SUMMARY_LENGTH = 120
MAX_NOTE_QUERY_LENGTH = 80
MAX_NOTE_HITS = 5
MAX_NOTE_ID_LENGTH = 200
MAX_NOTE_BODY_LENGTH = 2000
MAX_NOTE_APPEND_LENGTH = 500
TODO_DOMAIN = "todo"
MAX_TODO_LISTS = 8
MAX_TODO_LIST_NAME_LENGTH = 32
MAX_TODO_ITEMS = 50
MAX_TODO_ITEM_LENGTH = 200


class AgendaRange(StrEnum):
    """How far `agenda` looks, in whole days of the household's time zone."""

    TODAY = "today"
    TOMORROW = "tomorrow"
    WEEK = "week"


class NoteSource(StrEnum):
    """Where a note came from. Provenance only: no source is trusted."""

    VOICE = "voice"
    EMAIL = "email"
    FILE = "file"


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    """One calendar event, reduced to what a voice client may hear.

    `start` and `end` are Home Assistant's own ISO texts (a date for an all-day event). A
    description, location, attendee or link has no field here, so none can leave the server.
    """

    start: str
    end: str
    all_day: bool
    summary: str


@dataclass(frozen=True, slots=True)
class AgendaWindow:
    """The time span one `agenda` call asks every calendar about: `start` up to `end`."""

    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True)
class NotesSearchRequest:
    """The arguments of `notes_search`: a plain substring, never a pattern.

    Raises:
        InvalidValueError: A blank or over-long query, or a limit outside 1 to `MAX_NOTE_HITS`.
    """

    query: str
    limit: int = MAX_NOTE_HITS

    def __post_init__(self) -> None:
        if not self.query.strip() or len(self.query) > MAX_NOTE_QUERY_LENGTH:
            raise InvalidValueError(f"query must be 1 to {MAX_NOTE_QUERY_LENGTH} characters")
        if not 1 <= self.limit <= MAX_NOTE_HITS:
            raise InvalidValueError(f"limit must be 1 to {MAX_NOTE_HITS}")


@dataclass(frozen=True, slots=True)
class NoteHit:
    """One search result: the opaque id `notes_read` takes, a title, and the provenance.

    `line` is the line the words stand on, so that a match is served even where `notes_read` cuts
    the note before it; empty when they span lines.
    """

    note_id: str
    title: str
    source: NoteSource
    line: str = ""


@dataclass(frozen=True, slots=True)
class Note:
    """One note as it is served: its body cut to `MAX_NOTE_BODY_LENGTH`, and whether it was cut.

    A cut body is the BEGINNING of the note, and of the voice inbox, which only ever grows, its
    newest lines.
    """

    note_id: str
    source: NoteSource
    body: str
    truncated: bool


def printable_line(text: str) -> str:
    """`text` as ONE printable line: a run of white space is one space, the unprintable is gone.

    So no line break, escape sequence, NUL or direction override reaches Home Assistant, a
    client's terminal or a log. Cut AFTER this: padding buys nothing.
    """
    kept = "".join(ch for ch in text if ch.isprintable() or ch.isspace())
    return " ".join(kept.split())


@dataclass(frozen=True, slots=True)
class TodoItem:
    """One open item of a to-do list, reduced to two fields where the reply is decoded.

    `summary` is third-party text: one printable line cut to `MAX_TODO_ITEM_LENGTH`. `uid` is
    Home Assistant's own handle, which completes the item and never leaves the server.
    """

    summary: str
    uid: str | None = None


_COMPLETED = "completed"


def open_todo_items(rows: Sequence[object]) -> tuple[TodoItem, ...]:
    """Reduce the rows of a to-do list to its open items, in the list's own order. Never raises.

    A row that is no object, is completed or has no usable summary is dropped, and so is every
    field but `summary` and `uid`: a description, a due date, a link cannot leave the server.
    """
    items: list[TodoItem] = []
    nothing: Mapping[str, object] = {}
    for row in rows:
        held = cast("Mapping[str, object]", row) if isinstance(row, Mapping) else nothing
        summary, uid = held.get("summary"), held.get("uid")
        line = printable_line(summary)[:MAX_TODO_ITEM_LENGTH] if isinstance(summary, str) else ""
        if line and held.get("status") != _COMPLETED:
            items.append(TodoItem(line, uid if isinstance(uid, str) and uid else None))
    return tuple(items)


@dataclass(frozen=True, slots=True)
class TodoItemRequest:
    """The arguments of `todo_add` and `todo_done`: ONE clean line, and which list by its name.

    Clean what a client sent with `printable_line` first. `list_name` None: the default list.
    `also` is `todo_add`'s alone: what else was named in the same breath, each a line of its own.

    Raises:
        InvalidValueError: An item that is not one printable line of 1 to `MAX_TODO_ITEM_LENGTH`,
            or more than `MOST_AT_ONCE` of them.
    """

    MOST_AT_ONCE: ClassVar[int] = 20

    item: str
    list_name: str | None = None
    also: tuple[str, ...] = ()

    @property
    def items(self) -> tuple[str, ...]:
        """Every item of the call, in the order it was said."""
        return (self.item, *self.also)

    def __post_init__(self) -> None:
        for item in self.items:
            if item != printable_line(item) or not 0 < len(item) <= MAX_TODO_ITEM_LENGTH:
                raise InvalidValueError(
                    f"item must be one printable line of 1 to {MAX_TODO_ITEM_LENGTH} characters"
                )
        if len(self.items) > self.MOST_AT_ONCE:
            raise InvalidValueError(f"at most {self.MOST_AT_ONCE} items go into one call")

"""The household mount's vocabulary: agenda ranges, calendar events, notes and their limits.

Everything a household read returns is third-party text, whoever wrote it and whenever.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.errors import InvalidValueError

MAX_AGENDA_EVENTS = 20
MAX_EVENT_SUMMARY_LENGTH = 120
MAX_NOTE_QUERY_LENGTH = 80
MAX_NOTE_HITS = 5
MAX_NOTE_ID_LENGTH = 200
MAX_NOTE_BODY_LENGTH = 2000
MAX_NOTE_APPEND_LENGTH = 500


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
    """One search result: the opaque id `notes_read` takes, a title, and the provenance."""

    note_id: str
    title: str
    source: NoteSource


@dataclass(frozen=True, slots=True)
class Note:
    """One note as it is served: its body cut to `MAX_NOTE_BODY_LENGTH`, and whether it was cut."""

    note_id: str
    source: NoteSource
    body: str
    truncated: bool

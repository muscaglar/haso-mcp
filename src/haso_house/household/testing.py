"""Fakes of the three household ports, for tests of whatever sits on top of them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from haso_house.domain import AgendaWindow, CalendarEvent, Note, NoteHit, NoteSource
from haso_house.household.calendar import Agenda
from haso_house.household.mail import MailboxError, UnseenMail
from haso_house.household.notes import AcceptedMail, NoteSearch, NotesError
from haso_house.ports import HouseError


@dataclass(slots=True)
class FakeCalendarSource:
    """Answers `events` with what a test gave it, or raises the error it was told to."""

    found: tuple[CalendarEvent, ...] = ()
    unresolved: int = 0
    error: HouseError | None = None
    asked: list[AgendaWindow] = field(default_factory=list[AgendaWindow])

    async def events(self, window: AgendaWindow) -> Agenda:
        """Remember the window; answer or fail as scripted."""
        self.asked.append(window)
        if self.error is not None:
            raise self.error
        return Agenda(self.found, self.unresolved)


@dataclass(slots=True)
class InMemoryNotes:
    """A `NotesStore` in a dict of id to body; `broken` makes every method raise `NotesError`."""

    bodies: dict[str, str] = field(default_factory=dict[str, str])
    appended: list[str] = field(default_factory=list[str])
    mail: list[AcceptedMail] = field(default_factory=list[AcceptedMail])
    broken: bool = False

    def search(self, query: str, limit: int) -> NoteSearch:
        """Substring search over the bodies; nothing is ever cut short."""
        self._check()
        found = [key for key, body in self.bodies.items() if query.casefold() in body.casefold()]
        return NoteSearch(tuple(NoteHit(key, key, NoteSource.FILE) for key in found[:limit]))

    def read(self, note_id: str) -> Note | None:
        """The note with exactly this id."""
        self._check()
        body = self.bodies.get(note_id)
        return None if body is None else Note(note_id, NoteSource.FILE, body, False)

    def append(self, text: str, at: datetime) -> None:
        """Remember the line."""
        self._check()
        self.appended.append(text)

    def add_mail(self, mail: AcceptedMail) -> None:
        """Remember the message."""
        self._check()
        self.mail.append(mail)

    def _check(self) -> None:
        if self.broken:
            raise NotesError("the fake notes store is broken")


@dataclass(slots=True)
class ScriptedMailbox:
    """A `Mailbox` holding raw messages by uid; remembers how each was filed.

    `down` fails the listing, and a uid in `lost` fails its fetch, as a dropped connection would.
    """

    messages: dict[str, bytes] = field(default_factory=dict[str, bytes])
    sizes: dict[str, int] = field(default_factory=dict[str, int])
    filed: dict[str, bool] = field(default_factory=dict[str, bool])
    lost: set[str] = field(default_factory=set[str])
    down: bool = False
    closed: int = 0

    def unseen(self) -> Sequence[UnseenMail]:
        """Every message not filed yet; `sizes` overrides a message's true size."""
        if self.down:
            raise MailboxError("scripted_down")
        return [
            UnseenMail(uid, self.sizes.get(uid, len(raw)))
            for uid, raw in self.messages.items()
            if uid not in self.filed
        ]

    def fetch(self, uid: str) -> bytes:
        """The raw message, unless the test lost it."""
        if uid in self.lost:
            raise MailboxError("scripted_lost")
        return self.messages[uid]

    def file(self, uid: str, *, rejected: bool) -> None:
        """Remember whether the message was rejected."""
        self.filed[uid] = rejected

    def close(self) -> None:
        """Count the close."""
        self.closed += 1

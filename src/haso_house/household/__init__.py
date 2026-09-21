"""The household mount's core: calendar, notes and mail ingest, each behind one small port.

`calendar.py`, `notes.py` and `mail.py` each hold a port, its one real adapter and nothing else;
`service.py` holds the four tools, `config.py` the household.yaml model, `testing.py` the fakes.
Everything this package returns is untrusted text, and reading it taints the caller's session.
"""

from haso_house.household.calendar import CalendarSource, HaCalendarSource, resolve_calendars
from haso_house.household.config import (
    HouseholdConfig,
    HouseholdConfigError,
    MailConfig,
    MailCredentials,
    parse_household,
    read_mail_credentials,
)
from haso_house.household.mail import ImapMailbox, Mailbox, MailIngest
from haso_house.household.notes import MarkdownNotes, NotesStore
from haso_house.household.service import AgendaService, HouseholdDesk, NotesService

__all__ = [
    "AgendaService",
    "CalendarSource",
    "HaCalendarSource",
    "HouseholdConfig",
    "HouseholdConfigError",
    "HouseholdDesk",
    "ImapMailbox",
    "MailConfig",
    "MailCredentials",
    "MailIngest",
    "Mailbox",
    "MarkdownNotes",
    "NotesService",
    "NotesStore",
    "parse_household",
    "read_mail_credentials",
    "resolve_calendars",
]

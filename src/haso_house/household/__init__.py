"""The household mount's core: calendar, notes, mail, to-do lists, phones and speech, each small.

`calendar.py`, `notes.py` and `mail.py` each hold a port, its one real adapter and nothing else;
`service.py` holds the calendar and notes tools, `todo.py` the three to-do tools over Home
Assistant's lists, `phones.py` the tool that puts a note on a listed person's phone, `config.py`
the household.yaml model, `testing.py` the fakes. Everything this package returns is untrusted
text, and reading it taints the caller's session unless household.yaml says `reads_taint: false`.
`speech.py` holds `say_in_room` and its section of household.yaml: it returns no text at all, and
has the owner's script say one line in another room. `asking.py` asks before a write, for a client
whose own `confirm` is `always`.
"""

from haso_house.household.asking import AskFirst
from haso_house.household.calendar import CalendarSource, HaCalendarSource, resolve_calendars
from haso_house.household.config import (
    MAX_CALENDARS,
    HouseholdConfig,
    HouseholdConfigError,
    MailConfig,
    MailCredentials,
    PhonesConfig,
    TodoConfig,
    parse_household,
    read_mail_credentials,
)
from haso_house.household.mail import ImapMailbox, Mailbox, MailIngest
from haso_house.household.notes import MarkdownNotes, NotesStore
from haso_house.household.phones import PhoneService
from haso_house.household.service import (
    AgendaService,
    HouseholdDesk,
    LastAction,
    NotesService,
)
from haso_house.household.speech import SpeechConfig, SpeechService
from haso_house.household.todo import TodoService

__all__ = [
    "MAX_CALENDARS",
    "AgendaService",
    "AskFirst",
    "CalendarSource",
    "HaCalendarSource",
    "HouseholdConfig",
    "HouseholdConfigError",
    "HouseholdDesk",
    "ImapMailbox",
    "LastAction",
    "MailConfig",
    "MailCredentials",
    "MailIngest",
    "Mailbox",
    "MarkdownNotes",
    "NotesService",
    "NotesStore",
    "PhoneService",
    "PhonesConfig",
    "SpeechConfig",
    "SpeechService",
    "TodoConfig",
    "TodoService",
    "parse_household",
    "read_mail_credentials",
    "resolve_calendars",
]

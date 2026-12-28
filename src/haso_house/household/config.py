"""household.yaml: the calendars, notes folder, mailbox, to-do lists and phones of the mount.

Every source is optional; a file with only `notes:` serves only the notes tools. `reads_taint`
says what a read costs the conversation that made it. Unknown keys are errors, and a message names
a path in the document, never a value from it. The `speech` section's model lives beside its
tool, in `speech.py`.
"""

from __future__ import annotations

import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)

from haso_house.domain import (
    MAX_TODO_LIST_NAME_LENGTH,
    MAX_TODO_LISTS,
    NOTIFY_ACTION_PATTERN,
    PHONE_TEXT_LENGTHS,
    TODO_DOMAIN,
    EntityRef,
    HasoError,
    MapsApp,
    printable_line,
)
from haso_house.household.speech import SpeechConfig

MAX_CALENDARS = 8
MAX_PHONE_PEOPLE = 8


class HouseholdConfigError(HasoError):
    """household.yaml, its notes directory or its credential file cannot be used as they are."""


def _known_zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("is not a time zone this machine knows") from error
    return name


def _ascii(value: str) -> str:
    if not value.isascii():  # imaplib can send nothing else
        raise ValueError("must be ASCII: write a non-ASCII folder name in IMAP modified UTF-7")
    return value


def _one_line(value: str) -> str:
    if value != printable_line(value):
        raise ValueError("must be one printable line, with single spaces")
    return value


def _todo_entity(ref: EntityRef) -> EntityRef:
    if ref.domain != TODO_DOMAIN:
        raise ValueError("must be an entity of the domain todo")
    return ref


class _Shape(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, str_strip_whitespace=True, str_min_length=1
    )


class CalendarConfig(_Shape):
    """The calendars `agenda` reads, by rename-proof reference, and the household's time zone."""

    calendars: Annotated[tuple[EntityRef, ...], Field(min_length=1, max_length=MAX_CALENDARS)]
    timezone: Annotated[str, AfterValidator(_known_zone)] = "UTC"


class NotesConfig(_Shape):
    """The Markdown folder the notes tools serve. It must exist and be writable at start-up."""

    directory: Path


class MailConfig(_Shape):
    """The ONE dedicated mailbox the ingest polls, and who may write to it.

    `authserv_id` is the name the RECEIVING provider stamps into `Authentication-Results`.
    """

    host: str
    port: Annotated[int, Field(ge=1, le=65535)] = 993
    credentials_file: Path
    authserv_id: str
    allowed_senders: Annotated[tuple[str, ...], Field(min_length=1, max_length=32)]
    rejected_folder: Annotated[str, AfterValidator(_ascii)] = "Rejected"
    poll_s: Annotated[float, Field(ge=30, le=86400)] = 300.0


class TodoListConfig(_Shape):
    """One to-do list, by rename-proof reference, under the short word the tools pick it by."""

    entity: Annotated[EntityRef, AfterValidator(_todo_entity)]
    name: Annotated[
        str,
        StringConstraints(pattern=r"^[a-z0-9][a-z0-9 _-]*$", max_length=MAX_TODO_LIST_NAME_LENGTH),
    ]


class TodoConfig(_Shape):
    """The ONLY to-do lists the to-do tools reach. `default` is the first list when left out."""

    lists: Annotated[tuple[TodoListConfig, ...], Field(min_length=1, max_length=MAX_TODO_LISTS)]
    default: str | None = None

    @model_validator(mode="after")
    def _names_are_unique_and_the_default_is_one_of_them(self) -> TodoConfig:
        names = [listed.name for listed in self.lists]
        if len(set(names)) != len(names):
            raise ValueError("two lists have the same name")
        if self.default is not None and self.default not in names:
            raise ValueError("default is not the name of a listed list")
        return self

    @property
    def names(self) -> tuple[str, ...]:
        """The owner's names, in the order of the document."""
        return tuple(listed.name for listed in self.lists)

    @property
    def default_name(self) -> str:
        """The list a call that names none is about."""
        return self.default or self.lists[0].name

    @property
    def refs(self) -> tuple[EntityRef, ...]:
        """The references of every listed list, in the order of the document."""
        return tuple(listed.entity for listed in self.lists)

    def ref_of(self, name: str) -> EntityRef | None:
        """The list the owner gave exactly this name; None for a stranger."""
        return next((listed.entity for listed in self.lists if listed.name == name), None)


class PhonePersonConfig(_Shape):
    """One person a note can be sent to: the name a caller says, their phone, their maps app."""

    name: Annotated[
        str, StringConstraints(max_length=PHONE_TEXT_LENGTHS["person"]), AfterValidator(_one_line)
    ]
    notify: Annotated[str, StringConstraints(pattern=NOTIFY_ACTION_PATTERN)]
    maps: MapsApp = MapsApp.APPLE


class PhonesConfig(_Shape):
    """The ONLY people `send_to_phone` reaches, in the order its description names them."""

    people: Annotated[
        tuple[PhonePersonConfig, ...], Field(min_length=1, max_length=MAX_PHONE_PEOPLE)
    ]

    @model_validator(mode="after")
    def _no_two_people_share_a_name(self) -> PhonesConfig:
        folded = [person.name.casefold() for person in self.people]
        if len(set(folded)) != len(folded):
            raise ValueError("two people have the same name, ignoring case")
        return self

    @property
    def names(self) -> tuple[str, ...]:
        """The names as household.yaml spells them, in its order."""
        return tuple(person.name for person in self.people)

    def person(self, asked: str) -> PhonePersonConfig | None:
        """The person whose name is `asked`, whole and ignoring case; None for a stranger."""
        wanted = asked.casefold()
        return next((person for person in self.people if person.name.casefold() == wanted), None)


class HouseholdConfig(_Shape):
    """The whole document. Mail is stored as notes, so `mail` needs `notes`.

    `reads_taint`: whether a read that succeeds taints the session that made it, which ends house
    control and the household writes in it. True unless the owner writes `false`, and only a
    YAML boolean is taken: a session tainted by anything else is refused as before either way.
    """

    calendar: CalendarConfig | None = None
    notes: NotesConfig | None = None
    mail: MailConfig | None = None
    todo: TodoConfig | None = None
    phones: PhonesConfig | None = None
    reads_taint: StrictBool = True
    speech: SpeechConfig | None = None


@dataclass(frozen=True, slots=True)
class MailCredentials:
    """The mailbox login. The password never appears in a `repr`, a log line or an error."""

    username: str
    password: str = field(repr=False)


def parse_household(raw: object) -> HouseholdConfig:
    """Validate the content of a household.yaml, all or nothing.

    None, what a file with nothing but comments in it holds, configures nothing.

    Raises:
        HouseholdConfigError: Invalid; the message names the first offending path only.
    """
    try:
        config = HouseholdConfig.model_validate({} if raw is None else raw)
    except ValidationError as error:
        first = error.errors(include_url=False, include_context=False, include_input=False)[0]
        path = ".".join(str(part) for part in first["loc"]) or "the document"
        problem = f"household.yaml: {path}: {first['msg']}"
    else:
        if config.mail is None or config.notes is not None:
            return config
        problem = "household.yaml: mail needs notes: accepted mail is stored as notes"
    # Raised out here, so that the validator's error, which holds the input, is not chained.
    raise HouseholdConfigError(problem)


def read_mail_credentials(path: Path) -> MailCredentials:
    """Read the username (line one) and the password (line two) of the mailbox.

    Raises:
        HouseholdConfigError: Unreadable, readable by group or others, not two lines or not ASCII.
    """
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as error:
        problem = f"mail credentials file cannot be read ({type(error).__name__})"
    else:
        if mode & 0o077:
            problem = "mail credentials file is readable by group or others: chmod 600 it"
        elif len(lines) < 2 or not lines[0].strip() or not lines[1]:  # noqa: PLR2004
            problem = "mail credentials file needs the username on line one, the password on two"
        elif not (lines[0] + lines[1]).isascii():
            problem = "mail credentials must be ASCII: imaplib LOGIN cannot send anything else"
        else:
            return MailCredentials(lines[0].strip(), lines[1])
    raise HouseholdConfigError(problem)

"""household.yaml: which calendars, which notes folder and which mailbox the household mount serves.

Every source is optional; a file with only `notes:` serves only the notes tools. Unknown keys are
errors, and a message names a path in the document, never a value from it.
"""

from __future__ import annotations

import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from haso_house.domain import EntityRef, HasoError

MAX_CALENDARS = 8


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


class HouseholdConfig(_Shape):
    """The whole document. Mail is stored as notes, so `mail` needs `notes`."""

    calendar: CalendarConfig | None = None
    notes: NotesConfig | None = None
    mail: MailConfig | None = None


@dataclass(frozen=True, slots=True)
class MailCredentials:
    """The mailbox login. The password never appears in a `repr`, a log line or an error."""

    username: str
    password: str = field(repr=False)


def parse_household(raw: object) -> HouseholdConfig:
    """Validate the content of a household.yaml, all or nothing.

    Raises:
        HouseholdConfigError: Invalid; the message names the first offending path only.
    """
    try:
        config = HouseholdConfig.model_validate(raw)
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

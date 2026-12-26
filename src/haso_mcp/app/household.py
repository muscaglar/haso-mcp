"""The household mount's corner of the composition root: household.yaml in, a wired mount out.

ADDING A HOUSEHOLD SOURCE: copy its module in `haso_house.household` (a port, one adapter), and
register the adapter in `_wired` below. Nothing else knows the concrete classes.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from mcp.server import Server

from haso_house import ha, household
from haso_house.domain import SpokenForms
from haso_house.ports import (
    AuditSink,
    CallGuard,
    ChallengeLedger,
    ClientDirectory,
    Clock,
    ConfigSource,
    ConfirmedWords,
    HaLink,
    HouseView,
    IdSource,
    RateLimiter,
    TaintLedger,
    Telemetry,
)
from haso_mcp.config import ConfigError, load_yaml, unreadable
from haso_mcp.household_server import HouseholdServices, build_household_server


@dataclass(frozen=True, slots=True)
class HouseholdDeps:
    """What the household mount shares with the rest of the server."""

    link: HaLink
    house: HouseView
    guard: CallGuard
    challenges: ChallengeLedger
    limiter: RateLimiter
    audit: AuditSink
    answers: ConfirmedWords
    undo: household.LastAction
    taint: TaintLedger
    clients: ClientDirectory
    clock: Clock
    ids: IdSource
    telemetry: Telemetry
    spoken: SpokenForms


@dataclass(frozen=True, slots=True)
class Household:
    """The wired mount: its config (for `lint`), its server, and its background services.

    `notes_shared`: the notes directory can be written by its group or by others; start-up and
    `lint` warn of it.
    """

    config: household.HouseholdConfig
    server: Server[Any]
    services: tuple[tuple[str, Callable[[], Coroutine[Any, Any, None]]], ...]
    notes_shared: bool = False


def wire_household(
    path: Path, deps: HouseholdDeps, mailbox: household.Mailbox | None = None
) -> Household:
    """Read household.yaml and wire the sources it configures; `mailbox` replaces IMAP in tests.

    Raises:
        ConfigError: The file, the notes directory or the mail credentials cannot be used.
    """
    try:
        raw = path.read_bytes()
        if not raw.strip():  # a copy that failed, or a full disk: no owner's way to say "nothing"
            raise household.HouseholdConfigError("household.yaml: the file is empty")
        return _wired(household.parse_household(load_yaml(raw)), deps, mailbox)
    except household.HouseholdConfigError as error:
        failure = ConfigError(ConfigSource.HOUSEHOLD_FILE, str(error))
    except OSError as error:  # a typo in the path, a directory, another user's: no YAML fault
        told = f"household file {path}: {unreadable(error)}"
        failure = ConfigError(ConfigSource.HOUSEHOLD_FILE, told, error_type=type(error).__name__)
    except (ValueError, RecursionError, yaml.YAMLError) as error:
        mark = getattr(error, "problem_mark", None)  # a line number is said, the line never
        where = f" (near line {mark.line + 1})" if mark else ""
        told = f"household file {path} cannot be read as YAML, or a key is written twice{where}"
        failure = ConfigError(ConfigSource.HOUSEHOLD_FILE, told, error_type=type(error).__name__)
    raise failure  # out here, so that a YAML error, which quotes the file, is not chained to it


def _wired(
    config: household.HouseholdConfig, deps: HouseholdDeps, mailbox: household.Mailbox | None
) -> Household:
    clock, telemetry = deps.clock, deps.telemetry
    reads_taint = config.reads_taint  # the desk does it, and the descriptions say so
    # The house's ONE book of questions: a client has one open question, whichever mount asked it.
    asking = household.AskFirst(
        deps.guard, deps.challenges, deps.limiter, deps.audit, deps.answers, clock, telemetry
    )
    desk = household.HouseholdDesk(
        deps.guard,
        deps.taint,
        clock,
        telemetry,
        reads_taint=reads_taint,
        asking=asking,
        last_action=deps.undo,
    )
    agenda = notes = store = todo = phones = None
    notes_shared = False
    if config.calendar is not None:
        source = household.HaCalendarSource(
            ha.HouseholdHa(deps.link), deps.house, config.calendar.calendars
        )
        zone = config.calendar.timezone  # the calendar's days and times are said in its zone
        agenda = household.AgendaService(desk, source, zone, spoken=deps.spoken)
    if config.notes is not None:
        directory = config.notes.directory
        if not directory.is_dir() or not os.access(directory, os.W_OK | os.X_OK):
            raise household.HouseholdConfigError("notes.directory is missing or not writable")
        # Never refused: a shared folder may be meant. But whoever else can write here can put
        # text in front of the language model and change what was dictated: start-up and `lint`
        # say so.
        notes_shared = bool(directory.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH))
        store = household.MarkdownNotes(directory)
        notes = household.NotesService(desk, store, _written_zone(config, deps.spoken))
    if config.todo is not None:
        lists = ha.TodoHa(deps.link, deps.house, config.todo.refs)
        todo = household.TodoService(desk, lists, config.todo)
    if config.phones is not None:
        actions = [person.notify for person in config.phones.people]
        phones = household.PhoneService(desk, ha.PhoneHa(deps.link, actions), config.phones)
    services: list[tuple[str, Callable[[], Coroutine[Any, Any, None]]]] = []
    if config.mail is not None and store is not None:
        if mailbox is None:
            login = household.read_mail_credentials(config.mail.credentials_file)
            mailbox = household.ImapMailbox(config.mail, login)
        ingest = household.MailIngest(mailbox, store, config.mail, clock, telemetry)
        services.append(("mail-ingest", ingest.run))
    server = build_household_server(
        HouseholdServices(
            agenda, notes, deps.guard, deps.clients, todo, phones, _speech(config, deps, desk)
        ),
        clock,
        deps.ids,
        telemetry,
        reads_taint=reads_taint,
        people=() if config.phones is None else config.phones.names,
        lists=() if config.todo is None else _default_first(config.todo),
    )
    return Household(config, server, tuple(services), notes_shared)


def _written_zone(config: household.HouseholdConfig, spoken: SpokenForms) -> tzinfo | None:
    """The zone the owner WROTE for the household, else the one policy.yaml says times in, if any.

    `calendar.timezone` left out is UTC by default, which nobody chose.
    """
    calendar = config.calendar
    if calendar is not None and "timezone" in calendar.model_fields_set:
        return ZoneInfo(calendar.timezone)
    return spoken.zone


def _default_first(todo: household.TodoConfig) -> tuple[str, ...]:
    """The names of the to-do lists as the tools' descriptions give them."""
    return tuple(sorted(todo.names, key=lambda name: name != todo.default_name))


def _speech(
    config: household.HouseholdConfig, deps: HouseholdDeps, desk: household.HouseholdDesk
) -> household.SpeechService | None:
    """`say_in_room`, when household.yaml has a `speech` section: its one script, its rooms."""
    if config.speech is None:
        return None
    speech = config.speech
    facade = ha.SpeechHa(deps.link, deps.house, speech.script, speech.names)
    return household.SpeechService(desk, facade, speech)

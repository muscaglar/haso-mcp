"""Requests to Home Assistant: the closed set of things the one connection can be asked.

Each request is a small frozen value whose type parameter names its reply, so
`await link.ask(FetchStates())` is typed as a tuple of `EntityState`. The classes say WHAT is
wanted in this project's own vocabulary; how that becomes Home Assistant frames (one command or
several, and their names) is known only to `haso_house.ha.commands`.

The set is closed on purpose. There is no "send this raw command" request, so nothing above the
connection can reach a Home Assistant command this file does not name.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar

from haso_house.domain.diagnostics import SystemLogEntry
from haso_house.domain.entities import Area, Entity, EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import LogbookEntry, NumericSummary, RecorderWindow, StateSample
from haso_house.domain.recognition import Recognition
from haso_house.domain.services import ServiceCall

MAX_SENTENCE_LENGTH = 500


class HaRequestKind(StrEnum):
    """The name of each request type. Bounded, so it is safe as a metric label.

    The values are this project's words, deliberately not Home Assistant's command names.
    """

    ACTUATE = "actuate"
    REGISTRIES = "registries"
    STATES = "states"
    ONE_STATE = "one_state"
    HISTORY = "history"
    STATISTICS = "statistics"
    LOGBOOK = "logbook"
    SYSTEM_LOG = "system_log"
    RECOGNISE = "recognise"


@dataclass(frozen=True, slots=True)
class HouseRegistries:
    """The registries, merged: the reply to `FetchRegistries`.

    Home Assistant's inheritance is already applied (an entity without an area takes its
    device's; labels are the entity's plus its device's), and disabled entities are left out.
    The registry list alone does not carry everything an `Entity` needs: the codec also reads the
    extended registry entries (aliases, device class) and the states (supported features, friendly
    name). An entity with no state yet has no supported features and, unless the registry knows
    better, no device class, which the NEVER list treats as the dangerous case.
    """

    entities: tuple[Entity, ...]
    areas: tuple[Area, ...]


class HaRequest[ReplyT]:
    """Base of every request. `ReplyT` is the type `HaLink.ask` returns for it."""

    __slots__ = ()
    kind: ClassVar[HaRequestKind]


@dataclass(frozen=True, slots=True)
class CallService(HaRequest[None]):
    """Actuate: make one service call from the frozen table, on explicit entity ids.

    The ONLY request that changes the house. Only `haso_house.ha.voice_ha` may construct it (a
    meta-test enforces that), and it does so only after its own NEVER re-check.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.ACTUATE
    call: ServiceCall


@dataclass(frozen=True, slots=True)
class FetchRegistries(HaRequest[HouseRegistries]):
    """Load every enabled entity and every area."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.REGISTRIES


@dataclass(frozen=True, slots=True)
class FetchStates(HaRequest[tuple[EntityState, ...]]):
    """Load the current state of every entity."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.STATES


@dataclass(frozen=True, slots=True)
class FetchState(HaRequest[EntityState | None]):
    """Load the current state of one entity; None when Home Assistant has no such entity."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.ONE_STATE
    entity_id: EntityId


@dataclass(frozen=True, slots=True)
class FetchHistory(HaRequest[tuple[StateSample, ...]]):
    """Load the state changes of some entities over a window, oldest first."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.HISTORY
    window: RecorderWindow


@dataclass(frozen=True, slots=True)
class FetchStatistics(HaRequest[tuple[NumericSummary, ...]]):
    """Load minimum, maximum and mean of numeric entities over a window, one row per entity."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.STATISTICS
    window: RecorderWindow


@dataclass(frozen=True, slots=True)
class FetchLogbook(HaRequest[tuple[LogbookEntry, ...]]):
    """Load logbook lines for some entities over a window, oldest first."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.LOGBOOK
    window: RecorderWindow


@dataclass(frozen=True, slots=True)
class FetchSystemLog(HaRequest[tuple[SystemLogEntry, ...]]):
    """Load Home Assistant's system log (warnings and errors since it started), newest first."""

    kind: ClassVar[HaRequestKind] = HaRequestKind.SYSTEM_LOG


@dataclass(frozen=True, slots=True)
class RecogniseSentence(HaRequest[Recognition]):
    """Ask what Home Assistant WOULD do with a sentence. Nothing is executed.

    Attributes:
        text: What speech-to-text heard.
        language: BCP 47 tag, such as `en-GB`.
        device_id: Home Assistant's id of a device in the speaker's room (the device of the
            client's anchor entity). It gives sentences that name no area ("turn on the lights")
            their area; without it Home Assistant does not match them at all.

    Raises:
        InvalidValueError: Empty or over-long text.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.RECOGNISE
    text: str
    language: str
    device_id: str | None = None

    def __post_init__(self) -> None:
        if not self.text.strip() or len(self.text) > MAX_SENTENCE_LENGTH:
            raise InvalidValueError(f"text must be 1 to {MAX_SENTENCE_LENGTH} characters")

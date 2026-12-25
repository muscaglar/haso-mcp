"""The closed set of typed requests the one Home Assistant connection accepts, and its events."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import ClassVar

from haso_house.domain.actions import Recognition
from haso_house.domain.challenges import EventOrigin
from haso_house.domain.entities import Area, Entity, EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.household import (
    MAX_TODO_ITEM_LENGTH,
    TODO_DOMAIN,
    AgendaWindow,
    CalendarEvent,
    TodoItem,
    printable_line,
)
from haso_house.domain.ids import EntityId, HaConnectionId, JsonValue, entity_domain
from haso_house.domain.location import HouseLocation
from haso_house.domain.phones import MAX_PUSH_BYTES, NOTIFY_ACTION_PATTERN, PhonePush
from haso_house.domain.queries import (
    LogbookEntry,
    NumericSummary,
    RecorderWindow,
    StateSample,
    SystemLogEntry,
)
from haso_house.domain.services import ServiceCall
from haso_house.domain.speech import (
    MAX_ROOM_NAME_LENGTH,
    MAX_SPOKEN_TEXT_LENGTH,
    SCRIPT_DOMAIN,
    is_spoken_line,
)
from haso_house.domain.weather import WEATHER_DOMAIN, ForecastEntry, ForecastKind

# ------------------------------------------------------------------------------------------------
# Requests to Home Assistant. The set is closed on purpose: there is no "send this raw command"
# request, and only `haso_house.ha.commands` knows how a request becomes frames.
# ------------------------------------------------------------------------------------------------

MAX_SENTENCE_LENGTH = 500


class HaRequestKind(StrEnum):
    """The name of each request type, in this project's words; safe as a metric label."""

    ACTUATE = "actuate"
    REGISTRIES = "registries"
    STATES = "states"
    ONE_STATE = "one_state"
    HISTORY = "history"
    STATISTICS = "statistics"
    LOGBOOK = "logbook"
    SYSTEM_LOG = "system_log"
    RECOGNISE = "recognise"
    CALENDAR = "calendar"
    WEATHER = "weather"
    TODO_ITEMS = "todo_items"
    TODO_ADD = "todo_add"
    TODO_COMPLETE = "todo_complete"
    LOCATION = "location"
    NOTIFY_PHONE = "notify_phone"
    NOTIFY_ACTIONS = "notify_actions"
    SPEECH = "speech"


@dataclass(frozen=True, slots=True)
class HouseRegistries:
    """The registries, merged: the reply to `FetchRegistries`.

    Home Assistant's inheritance is already applied and disabled entities are left out.
    `unreadable` are the entities that were left out because their row could not be read.
    """

    entities: tuple[Entity, ...]
    areas: tuple[Area, ...]
    unreadable: frozenset[EntityId] = frozenset()


class HaRequest[ReplyT]:
    """Base of every request. `ReplyT` is the type `HaLink.ask` returns for it."""

    __slots__ = ()
    kind: ClassVar[HaRequestKind]


@dataclass(frozen=True, slots=True)
class CallService(HaRequest[None]):
    """Actuate: make one service call from the frozen table, on explicit entity ids.

    The ONLY request that actuates through the frozen table; only `VoiceHa` builds it, after its
    NEVER re-check.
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
class FetchLocation(HaRequest[HouseLocation]):
    """Load where the house is: Home Assistant's core configuration, reduced to the location.

    A read of the configuration Home Assistant keeps for itself, not a service call. It takes
    nothing from anybody; only `LocationHa` builds it, and of the reply only `HouseLocation`'s
    fields survive decoding.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.LOCATION


@dataclass(frozen=True, slots=True)
class FetchNotifyActions(HaRequest[frozenset[str]]):
    """Load the names of the actions under `notify`, one of which each phone's app registers.

    A read of the list of actions, not a call of one. It takes nothing from anybody; only
    `NotifyActionsHa` builds it, for `haso-mcp lint`, and only the names survive decoding.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.NOTIFY_ACTIONS


@dataclass(frozen=True, slots=True)
class RecogniseSentence(HaRequest[Recognition]):
    """Ask what Home Assistant WOULD do with a sentence. Nothing is executed.

    `device_id` is a device in the speaker's room; without it area-less sentences do not match.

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


@dataclass(frozen=True, slots=True)
class GetCalendarEvents(HaRequest[tuple[CalendarEvent, ...]]):
    """Read one calendar's events inside a window, oldest first. A response-only service.

    Not an actuation and not part of the frozen service table; only `HouseholdHa` builds it.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.CALENDAR
    entity_id: EntityId
    window: AgendaWindow


@dataclass(frozen=True, slots=True)
class GetWeatherForecast(HaRequest[tuple[ForecastEntry, ...]]):
    """Read one weather entity's forecast, reduced to typed entries. A response-only service.

    Not an actuation and not part of the frozen service table; only `WeatherHa` builds it, for
    the one entity policy.yaml names. Nothing of it is a caller's: there is no domain and no
    service to choose, and the entity must be a weather entity.

    Raises:
        InvalidValueError: An entity id of another domain than `weather`.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.WEATHER
    entity_id: EntityId
    forecast: ForecastKind

    def __post_init__(self) -> None:
        if not self.entity_id.startswith(f"{WEATHER_DOMAIN}."):
            raise InvalidValueError("a forecast is read from a weather entity and nothing else")


def _only_a_todo_list(entity_id: EntityId) -> None:
    if not entity_id.startswith(f"{TODO_DOMAIN}."):
        raise InvalidValueError("a to-do request names a to-do list and nothing else")


@dataclass(frozen=True, slots=True)
class GetTodoItems(HaRequest[tuple[TodoItem, ...]]):
    """Read the OPEN items of one to-do list: summary and uid only. A response-only service.

    The three to-do requests are not part of the frozen service table and never pass the
    executor; only `TodoHa` builds them, for a list household.yaml names. Nothing of them is a
    caller's: there is no domain and no service to choose, and the entity must be a to-do list.

    Raises:
        InvalidValueError: An entity id of another domain than `todo`.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.TODO_ITEMS
    entity_id: EntityId

    def __post_init__(self) -> None:
        _only_a_todo_list(self.entity_id)


@dataclass(frozen=True, slots=True)
class AddTodoItem(HaRequest[None]):
    """Add one item to one to-do list.

    Raises:
        InvalidValueError: Another domain's entity, or a summary that is not one printable line
            of 1 to `MAX_TODO_ITEM_LENGTH` characters.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.TODO_ADD
    entity_id: EntityId
    summary: str

    def __post_init__(self) -> None:
        _only_a_todo_list(self.entity_id)
        clean = self.summary == printable_line(self.summary)
        if not clean or not 0 < len(self.summary) <= MAX_TODO_ITEM_LENGTH:
            raise InvalidValueError("an item is one printable line of limited length")


@dataclass(frozen=True, slots=True)
class CompleteTodoItem(HaRequest[None]):
    """Mark one item of one to-do list completed; `item` is the uid (or summary) that was READ.

    `completed` is the only status this project can write: there is no field for another.

    Raises:
        InvalidValueError: An entity id of another domain than `todo`.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.TODO_COMPLETE
    entity_id: EntityId
    item: str

    def __post_init__(self) -> None:
        _only_a_todo_list(self.entity_id)


@dataclass(frozen=True, slots=True)
class NotifyPhone(HaRequest[None]):
    """Put one push on one phone: the Companion app's legacy per-phone action `notify.<action>`.

    Not an actuation and not part of the frozen service table; only `PhoneHa` builds it, for an
    action household.yaml names. Nothing of it is a caller's to choose: the domain is `notify`,
    the action is the owner's, and the push holds what `PhonePush` allows and nothing more.

    Raises:
        InvalidValueError: An action that is not one Companion app phone's (`notify` itself would
            reach every phone), or a push of `MAX_PUSH_BYTES` or more, which a push service would
            refuse or cut.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.NOTIFY_PHONE
    action: str
    push: PhonePush

    def __post_init__(self) -> None:
        if re.fullmatch(NOTIFY_ACTION_PATTERN, self.action) is None:
            raise InvalidValueError("a notify action is one phone's: mobile_app_ and a-z, 0-9, _")
        if self.push.size >= MAX_PUSH_BYTES:
            raise InvalidValueError(f"a push must stay under {MAX_PUSH_BYTES} bytes")


@dataclass(frozen=True, slots=True)
class StartSpeechScript(HaRequest[None]):
    """Start the owner's speech script with its two variables, without waiting for it to end.

    Not an actuation of the frozen table, though Home Assistant takes it as `script.turn_on`; only
    `SpeechHa` builds it, for the one script household.yaml names. `room` and `message` are the
    ONLY variables: there is no field for another, for a service or for any other data.

    Raises:
        InvalidValueError: An entity id of another domain than `script`, or a room or a message
            that is not one clean line of limited length.
    """

    kind: ClassVar[HaRequestKind] = HaRequestKind.SPEECH
    entity_id: EntityId
    room: str
    message: str

    def __post_init__(self) -> None:
        if entity_domain(self.entity_id) != SCRIPT_DOMAIN:
            raise InvalidValueError("speech is a script being started, and nothing else")
        if not (
            is_spoken_line(self.room, MAX_ROOM_NAME_LENGTH)
            and is_spoken_line(self.message, MAX_SPOKEN_TEXT_LENGTH)
        ):
            raise InvalidValueError("a room and a message are each one short, clean line")

    @property
    def variables(self) -> dict[str, JsonValue]:
        """What the script is handed: the room as household.yaml spells it, and the words."""
        return {"room": self.room, "message": self.message}


# ------------------------------------------------------------------------------------------------
# Events the connection to Home Assistant delivers to the rest of the server.
# ------------------------------------------------------------------------------------------------


class RegistryKind(StrEnum):
    """Which registry changed. Any change means the mirror must reload the registries."""

    ENTITY = "entity"
    DEVICE = "device"
    AREA = "area"
    LABEL = "label"


class LinkDownReason(StrEnum):
    """Why the connection ended. Bounded, so it is safe as a metric label."""

    CLOSED_BY_PEER = "closed_by_peer"
    AUTH_REJECTED = "auth_rejected"
    TIMEOUT = "timeout"
    TRANSPORT_ERROR = "transport_error"
    SHUTDOWN = "shutdown"


@dataclass(frozen=True, slots=True)
class StateChanged:
    """An entity's state changed; `fired_at` is Home Assistant's event time (UTC).

    `old_state` is None for a new entity and `new_state` for a removed one.
    """

    entity_id: EntityId
    old_state: EntityState | None
    new_state: EntityState | None
    fired_at: datetime
    origin: EventOrigin


@dataclass(frozen=True, slots=True)
class RegistryChanged:
    """An entry of a registry was created, updated or removed.

    `describes_only`: the update touched only how a thing is described (its feature mask, its
    icon, a firmware version), which no permission is read from. False when that is not certain.
    """

    registry: RegistryKind
    fired_at: datetime
    describes_only: bool = False


@dataclass(frozen=True, slots=True)
class LinkUp:
    """The connection is authenticated and its subscriptions are restored.

    Nothing may actuate until the mirror has reloaded the registries over this connection.
    """

    connection_id: HaConnectionId
    at: datetime


@dataclass(frozen=True, slots=True)
class LinkDown:
    """The connection was lost. Requests fail with `HouseUnavailableError` until `LinkUp`."""

    reason: LinkDownReason
    at: datetime


type HouseEvent = StateChanged | RegistryChanged | LinkUp | LinkDown
"""Everything a `HouseEventSource` listener can receive. Exhaustive: match on the classes."""

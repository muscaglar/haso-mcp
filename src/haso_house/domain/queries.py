"""Reading the house: find and resolve, the query tool's readings, and operator diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.actions import (
    DEFAULT_LANGUAGE,
    MAX_UTTERANCE_LENGTH,
    ActionKind,
    TargetSelector,
    check_look,
)
from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, ClientId, EntityId, entity_domain
from haso_house.domain.lights import LightLook

# ------------------------------------------------------------------------------------------------
# Target resolution and entity search: from what a person said to concrete entities.
# ------------------------------------------------------------------------------------------------

MAX_FIND_LIMIT = 8


class ResolutionStatus(StrEnum):
    """How resolving a `TargetSelector` ended."""

    MATCHED = "matched"
    NO_MATCH = "no_match"
    UNKNOWN_AREA = "unknown_area"
    UNKNOWN_ENTITY = "unknown_entity"
    EMPTY_SELECTOR = "empty_selector"


@dataclass(frozen=True, slots=True)
class Resolution:
    """The result of resolving a selector against one snapshot. The resolver NEVER truncates.

    Attributes:
        entities: Every match, ordered by entity id; empty unless MATCHED.
        area_id: The area resolved in; the caller's own (from its key) when the selector had none.
        unknown_ids: Explicit ids that do not exist (UNKNOWN_ENTITY only).
    """

    status: ResolutionStatus
    entities: tuple[Entity, ...] = ()
    area_id: AreaId | None = None
    unknown_ids: tuple[EntityId, ...] = ()

    @property
    def entity_ids(self) -> tuple[EntityId, ...]:
        """The ids of the matched entities, in order."""
        return tuple(entity.entity_id for entity in self.entities)


@dataclass(frozen=True, slots=True)
class FindRequest:
    """The arguments of the `find` tool; an `area` of None searches all the client may read.

    Raises:
        InvalidValueError: A limit outside 1..`MAX_FIND_LIMIT`.
    """

    query: str | None = None
    area: str | None = None
    domain: str | None = None
    limit: int = MAX_FIND_LIMIT

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= MAX_FIND_LIMIT:
            raise InvalidValueError(f"limit must be 1 to {MAX_FIND_LIMIT}")


@dataclass(frozen=True, slots=True)
class FindResult:
    """The entities a search found, best match first; `total` counts every match."""

    hits: tuple[Entity, ...]
    total: int

    @property
    def truncated(self) -> bool:
        """True when more entities matched than were returned."""
        return self.total > len(self.hits)


# ------------------------------------------------------------------------------------------------
# Reading the house: the `query` tool's request and the recorder data it is answered from.
# ------------------------------------------------------------------------------------------------

MAX_QUERY_ENTITIES = 8
MAX_PERIOD_HOURS = 168
DEFAULT_PERIOD_HOURS = 24
MAX_RECORDER_ROWS = 2000
"""Most rows any single recorder read may return, whoever asks."""
DEFAULT_RECORDER_ROWS = 500


class QueryKind(StrEnum):
    """The closed set of questions `query` can answer. The wire value is the `kind` argument."""

    STATE = "state"
    """What is it now? Answered from the mirror; no recorder access."""

    LAST_CHANGED = "last_changed"
    """When did it last change? A dropout is no change, so what the mirror saw written within the
    period is looked up in the history. Without a recorder the mirror's own moment stands."""

    WHEN_WAS = "when_was"
    """When did it last come into `state`? Needs history."""

    HOW_LONG_ON = "how_long_on"
    """For how long was it in `state` (default `on`) during the period? Needs history."""

    MIN_MAX_AVG = "min_max_avg"
    """Lowest, highest and mean of a numeric sensor over the period. Needs statistics."""

    SUMMARY = "summary"
    """A count of states per domain for an area. Answered from the mirror."""


@dataclass(frozen=True, slots=True)
class ReadQuery:
    """The arguments of the `query` tool; `targets.name` is not used.

    `state` is the state of interest for WHEN_WAS and HOW_LONG_ON. For STATE and LAST_CHANGED it
    narrows a description to the entities that are in it now.

    Raises:
        InvalidValueError: More than 8 ids, or a period outside 1..168 hours.
    """

    kind: QueryKind
    targets: TargetSelector
    state: str | None = None
    period_hours: int = DEFAULT_PERIOD_HOURS

    def __post_init__(self) -> None:
        if len(self.targets.entity_ids) > MAX_QUERY_ENTITIES:
            raise InvalidValueError(f"at most {MAX_QUERY_ENTITIES} entity ids")
        if not 1 <= self.period_hours <= MAX_PERIOD_HOURS:
            raise InvalidValueError(f"period_hours must be 1 to {MAX_PERIOD_HOURS}")


@dataclass(frozen=True, slots=True)
class RecorderWindow:
    """Which entities and which stretch of time (UTC) a recorder read covers, and how much of it.

    When the recorder holds more than `max_rows`, the NEWEST rows are returned, oldest first.

    Raises:
        InvalidValueError: No entity, `end <= start`, or `max_rows` outside 1..`MAX_RECORDER_ROWS`.
    """

    entity_ids: tuple[EntityId, ...]
    start: datetime
    end: datetime
    max_rows: int = DEFAULT_RECORDER_ROWS

    def __post_init__(self) -> None:
        if not self.entity_ids or self.end <= self.start:
            raise InvalidValueError("a recorder window needs entities and start < end")
        if not 1 <= self.max_rows <= MAX_RECORDER_ROWS:
            raise InvalidValueError(f"max_rows must be 1 to {MAX_RECORDER_ROWS}")


@dataclass(frozen=True, slots=True)
class StateSample:
    """One point of an entity's history: it took `state` at `at`."""

    entity_id: EntityId
    state: str
    at: datetime


@dataclass(frozen=True, slots=True)
class NumericSummary:
    """Minimum, maximum and mean of a numeric entity over a window."""

    entity_id: EntityId
    minimum: float
    maximum: float
    mean: float
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class LogbookEntry:
    """One line of Home Assistant's logbook.

    `message` is third-party text: operators only, redacted, marked untrusted, never spoken.
    """

    at: datetime
    name: str
    message: str
    entity_id: EntityId | None = None


# ------------------------------------------------------------------------------------------------
# Operator diagnostics: read-only views for the person who maintains the house.
# ------------------------------------------------------------------------------------------------

MAX_LISTING_LIMIT = 200
MAX_TAIL_LIMIT = 200
DEFAULT_ROWS = 50
"""How many rows a listing or a tail returns when the caller names no limit."""
MAX_HISTORY_ENTITIES = 8
MAX_HISTORY_HOURS = 168

ATTRIBUTE_ALLOW_LIST = frozenset(
    {
        "friendly_name",
        "device_class",
        "unit_of_measurement",
        "supported_features",
        "brightness",
        "color_temp_kelvin",
        "temperature",
        "current_temperature",
        "hvac_mode",
        "hvac_action",
        "current_position",
        "volume_level",
        "is_volume_muted",
        "media_title",
        "source",
        "battery_level",
        "rssi",
        "signal_strength",
    }
)
"""State attributes an operator result may contain; everything else is dropped.

An allow-list because integrations put tokens in attributes, and new ones keep appearing.
`rssi` and `signal_strength` are a device's radio signal (dBm, or a word such as "good"): a tracker
or a phone app's entity, whose signal would say who is at home, is not served at all (`is_served`).
"""

THIRD_PARTY_ATTRIBUTES = frozenset({"media_title", "source"})
"""Allow-listed attributes whose text a third party wrote; such a result is marked untrusted."""

OCCUPANCY_DOMAINS = frozenset({"person", "device_tracker", "zone", "alarm_control_panel"})
"""Domains whose past states record who was at home and when (a zone's state counts people, an
alarm panel's `armed_away` says nobody was).

Their history, logbook and current state are not served, even to operators.
"""

OCCUPANCY_PLATFORMS = frozenset({"mobile_app", "bermuda"})
"""Platforms whose entities are a person's trail under ANY domain: the Companion app's sensors
hold a phone's street address, its Wi-Fi network and its last notification, and Bermuda's the room
a phone is in, by its Bluetooth. A sensor of any other platform that says as much wears the label
`PRIVATE_LABEL`: nobody can tell it from a thermometer."""


class ListingKind(StrEnum):
    """What `registry_list` lists, from the server's own mirror."""

    ENTITIES = "entities"
    AREAS = "areas"
    CLIENTS = "clients"


@dataclass(frozen=True, slots=True)
class ListingRequest:
    """The arguments of `registry_list`.

    Raises:
        InvalidValueError: A limit outside 1..200.
    """

    kind: ListingKind
    area: str | None = None
    domain: str | None = None
    limit: int = DEFAULT_ROWS

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= MAX_LISTING_LIMIT:
            raise InvalidValueError(f"limit must be 1 to {MAX_LISTING_LIMIT}")


@dataclass(frozen=True, slots=True)
class HistoryRequest:
    """The arguments of the operator tools `history` and `logbook`.

    Raises:
        InvalidValueError: No entity or more than 8, an entity of an occupancy domain, or a
            period outside 1..168 hours.
    """

    entity_ids: tuple[EntityId, ...]
    period_hours: int = 24

    def __post_init__(self) -> None:
        if not 0 < len(self.entity_ids) <= MAX_HISTORY_ENTITIES:
            raise InvalidValueError(f"give 1 to {MAX_HISTORY_ENTITIES} entity ids")
        if any(entity_domain(entity_id) in OCCUPANCY_DOMAINS for entity_id in self.entity_ids):
            raise InvalidValueError(
                "the history of people, trackers, zones and alarm panels is not served"
            )
        if not 1 <= self.period_hours <= MAX_HISTORY_HOURS:
            raise InvalidValueError(f"period_hours must be 1 to {MAX_HISTORY_HOURS}")


@dataclass(frozen=True, slots=True)
class TailRequest:
    """The arguments of the operator tools `system_log` and `audit_tail`: the newest `limit` rows.

    Raises:
        InvalidValueError: A limit outside 1..200.
    """

    limit: int = DEFAULT_ROWS

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= MAX_TAIL_LIMIT:
            raise InvalidValueError(f"limit must be 1 to {MAX_TAIL_LIMIT}")


class SystemLogLevel(StrEnum):
    """Severity of a Home Assistant system log entry."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass(frozen=True, slots=True)
class SystemLogEntry:
    """One entry of Home Assistant's system log.

    `message` is third-party text: operators see it after redaction, marked as untrusted data.
    """

    at: datetime
    level: SystemLogLevel
    source: str
    message: str
    count: int = 1


@dataclass(frozen=True, slots=True)
class ExplainedAction:
    """The action half of a `policy_explain` question: what `act` takes, minus the key.

    Raises:
        InvalidValueError: A look that does not fit the action, as for `act` (`check_look`).
    """

    kind: ActionKind
    targets: TargetSelector
    value: float | str | None = None
    unit: str | None = None
    look: LightLook | None = None

    def __post_init__(self) -> None:
        check_look(self.kind, self.value, self.unit, self.look)


@dataclass(frozen=True, slots=True)
class ExplainRequest:
    """The arguments of `policy_explain`: evaluate as if `client_id` had asked, and only evaluate.

    Exactly one of `utterance` and `action` is given; the turn is assumed clean and wake-worded.

    Raises:
        InvalidValueError: Both or neither were given, or the sentence is blank or too long.
    """

    client_id: ClientId
    utterance: str | None = None
    action: ExplainedAction | None = None
    language: str = DEFAULT_LANGUAGE

    def __post_init__(self) -> None:
        if (self.utterance is None) == (self.action is None):
            raise InvalidValueError("give exactly one of utterance and action")
        text = self.utterance
        if text is not None and (not text.strip() or len(text) > MAX_UTTERANCE_LENGTH):
            raise InvalidValueError(f"utterance must be 1 to {MAX_UTTERANCE_LENGTH} characters")

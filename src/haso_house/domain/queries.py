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
)
from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, ClientId, EntityId, entity_domain

# ------------------------------------------------------------------------------------------------
# Target resolution and entity search: from what a person said to concrete entities.
# ------------------------------------------------------------------------------------------------

MAX_FIND_LIMIT = 8


class ResolutionStatus(StrEnum):
    """How resolving a `TargetSelector` ended."""

    MATCHED = "matched"
    """At least one entity matched; `entities` holds ALL of them."""

    NO_MATCH = "no_match"
    """The selector was understood but nothing in the house fits it."""

    UNKNOWN_AREA = "unknown_area"
    """The named area does not exist."""

    UNKNOWN_ENTITY = "unknown_entity"
    """At least one explicit entity id does not exist; `unknown_ids` lists them."""

    EMPTY_SELECTOR = "empty_selector"
    """The selector named nothing at all."""


@dataclass(frozen=True, slots=True)
class Resolution:
    """The result of resolving a selector against one snapshot.

    The resolver NEVER truncates: `entities` is every match, however many. Deciding that a set is
    too large is the policy engine's job, and it refuses rather than trims.

    Attributes:
        status: How resolution ended.
        entities: Every matching entity, ordered by entity id. Empty unless MATCHED.
        area_id: The area the selector was resolved in, when one applied. For a selector without
            an area this is the caller's own area, taken from its key.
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
    """The arguments of the `find` tool.

    Attributes:
        query: Free words to match against names and aliases.
        area: An area as a person would say it; None searches everything the client may read.
        domain: Restrict to one domain.
        limit: Most hits to return, 1 to 8.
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
    """The entities a search found, best match first.

    Attributes:
        hits: At most `limit` entities.
        total: How many matched in all. `total > len(hits)` is how truncation is made explicit.
    """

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
    """When did it last change? Answered from the mirror."""

    WHEN_WAS = "when_was"
    """When was it last in `state`? Needs history."""

    HOW_LONG_ON = "how_long_on"
    """For how long was it in `state` (default `on`) during the period? Needs history."""

    MIN_MAX_AVG = "min_max_avg"
    """Lowest, highest and mean of a numeric sensor over the period. Needs statistics."""

    SUMMARY = "summary"
    """A count of states per domain for an area. Answered from the mirror."""


@dataclass(frozen=True, slots=True)
class ReadQuery:
    """The arguments of the `query` tool.

    Attributes:
        kind: The question.
        targets: What it is about; at most 8 explicit ids. `name` is not used by `query`.
        state: The state of interest for WHEN_WAS and HOW_LONG_ON.
        period_hours: How far back to look, 1 to 168.

    Raises:
        InvalidValueError: Too many ids or a period outside 1..168 hours.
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
    """Which entities and which stretch of time a recorder read covers, and how much of it.

    Attributes:
        entity_ids: The entities to read.
        start: Beginning of the window (UTC).
        end: End of the window (UTC).
        max_rows: Most rows to return. When the recorder holds more, the NEWEST `max_rows` are
            returned, oldest first; a reply of exactly `max_rows` rows may therefore be truncated
            and callers report it as such. Eight entities over a week can be a very long list.

    Raises:
        InvalidValueError: No entity, an end that is not after the start, or a row cap outside
            1..`MAX_RECORDER_ROWS`.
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

    `message` is third-party text. It goes to operators only, after redaction, marked as
    untrusted data; it is never spoken and never logged by this server.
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
    }
)
"""State attributes an operator result may contain. Everything else is dropped.

An allow-list, not a block-list: integrations put tokens in attributes (camera access tokens,
entity pictures with signed URLs, webhook ids) and new ones appear with every release.
"""

THIRD_PARTY_ATTRIBUTES = frozenset({"media_title", "source"})
"""Allow-listed attributes whose text a third party wrote (a track title, an input's name).

A result that carries one is marked `"untrusted": true`, like logbook and system-log text.
"""

OCCUPANCY_DOMAINS = frozenset({"person", "device_tracker", "zone"})
"""Domains whose past states are a record of who was at home and when.

A zone's state is the number of people in it, so the history of `zone.home` is that record too.

Operators may list these entities and see their registry entry, but their HISTORY and LOGBOOK
are not served, and `entity_get` leaves their state out: a stolen or manipulated operator key
must not be a week of occupancy data.
"""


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
            raise InvalidValueError("the history of people and device trackers is not served")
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
    """The action half of a `policy_explain` question: what `act` would be asked, minus the key.

    It has no idempotency key because nothing will ever run.
    """

    kind: ActionKind
    targets: TargetSelector
    value: float | str | None = None
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class ExplainRequest:
    """The arguments of `policy_explain`: evaluate as if `client` had asked, and only evaluate.

    Exactly one of `utterance` and `action` is given. The question is evaluated as a clean turn
    that began with a wake word, so the answer shows the tier and not an incidental taint.

    Attributes:
        client_id: The client to evaluate as.
        utterance: A sentence to put through the fast path's planner first.
        action: An action, as `act` would receive it.
        language: BCP 47 tag of `utterance`.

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

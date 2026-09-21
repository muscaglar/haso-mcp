"""Operator diagnostics: read-only views for the person who maintains the house."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.actions import ActionKind, TargetSelector
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, EntityId, entity_domain

MAX_LISTING_LIMIT = 200
MAX_TAIL_LIMIT = 200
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

OCCUPANCY_DOMAINS = frozenset({"person", "device_tracker"})
"""Domains whose past states are a record of who was at home and when.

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
    limit: int = 50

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

    limit: int = 50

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
        InvalidValueError: Both or neither were given.
    """

    client_id: ClientId
    utterance: str | None = None
    action: ExplainedAction | None = None
    language: str = "en-GB"

    def __post_init__(self) -> None:
        if (self.utterance is None) == (self.action is None):
            raise InvalidValueError("give exactly one of utterance and action")

"""Reading the house: the `query` tool's request and the recorder data it is answered from."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.actions import TargetSelector
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId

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

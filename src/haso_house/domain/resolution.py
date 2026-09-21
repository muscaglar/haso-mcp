"""Target resolution and entity search: from what a person said to concrete entities."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, EntityId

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

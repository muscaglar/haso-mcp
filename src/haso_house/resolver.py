"""From what a person said to concrete entities: target resolution and entity search.

Both operations are pure functions of a `HouseSnapshot`. `resolve` serves the actuation path and
is deliberately literal: it returns EVERY entity a selector names and never trims the set, because
deciding that a set is too large is the policy engine's job, and the engine refuses rather than
trims. It applies no permission either; policy runs afterwards, on the resolved ids. `find` serves
reading: it ranks and cuts, but only among the entities its caller says the client may read.

Text from a caller is only ever folded (case, white space) and compared. Nothing is built from it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from haso_house.domain.actions import ALL_AREAS, TargetSelector
from haso_house.domain.clients import Client
from haso_house.domain.entities import Area, Entity
from haso_house.domain.ids import AreaId, EntityId
from haso_house.domain.resolution import FindRequest, FindResult, Resolution, ResolutionStatus
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.clock import Clock
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_metrics import MetricName

_EXACT = 4
"""The query IS a name or an alias of the entity."""

_PREFIX = 3
"""A name or an alias starts with the query."""

_WITHIN = 2
"""The query appears, as it was said, inside a name or an alias."""

_WORDS = 1
"""Every word of the query appears somewhere in the entity's names, area or domain."""

_NO_MATCH = 0


class TargetResolver:
    """Resolves selectors and searches entities; implements the `TargetLookup` port.

    Args:
        clock: Measures how long a resolution took, and is read for nothing else.
        telemetry: Where each resolution is reported, as a status and a COUNT, never as ids.
    """

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        self._clock = clock
        self._telemetry = telemetry

    def resolve(
        self, selector: TargetSelector, client: Client, snapshot: HouseSnapshot
    ) -> Resolution:
        """Resolve `selector` to EVERY entity it names, ordered by entity id. Never truncates.

        Explicit ids must all exist, and then nothing else in the selector is looked at.
        Otherwise the area decides where to look: absent means the caller's own room, which
        comes from `client.area` and from nowhere else; `*` means the whole house; any other
        text is an area's name or alias, in any case, or else its id. `domain` and `name` then
        narrow the set, the name being an exact name or alias of the entity, in any case.
        """
        started = self._clock.monotonic()
        with self._telemetry.span(SpanName.RESOLVER_RESOLVE) as span:
            resolution = _resolve(selector, client, snapshot)
            span.set(status=resolution.status, matched=len(resolution.entities))
        self._telemetry.event(
            LogEvent.RESOLVER_RESOLVED, status=resolution.status, matched=len(resolution.entities)
        )
        self._telemetry.observe(MetricName.RESOLVER_DURATION, self._clock.monotonic() - started)
        return resolution

    def find(
        self,
        request: FindRequest,
        client: Client,
        searchable: Sequence[Entity],
        snapshot: HouseSnapshot,
    ) -> FindResult:
        """Search `searchable`, and nothing else, best match first; cut to `request.limit`.

        The caller hands in what the client may read, so an entity it may not read can neither
        push a readable match out of the result nor be counted in `total`. `snapshot` is only
        asked what the areas are called. A match ranks by whether the query is a name or alias,
        starts one, appears inside one, or has all its words somewhere in the entity's names,
        area or domain. Equal matches list the caller's own room first, then go by entity id.
        """
        areas = _area_filter(request.area, snapshot)
        domain = None if request.domain is None else _folded(request.domain)
        query = _folded(request.query or "")
        ranked: list[tuple[int, bool, EntityId, Entity]] = []
        for entity in searchable:
            score = _score(query, entity, snapshot) if _passes(entity, domain, areas) else _NO_MATCH
            if score != _NO_MATCH:
                elsewhere = entity.area_id != client.area
                ranked.append((-score, elsewhere, entity.entity_id, entity))
        ranked.sort(key=lambda row: row[:3])
        return FindResult(tuple(row[3] for row in ranked[: request.limit]), len(ranked))


def _resolve(selector: TargetSelector, client: Client, snapshot: HouseSnapshot) -> Resolution:
    if selector.is_empty:
        return Resolution(ResolutionStatus.EMPTY_SELECTOR)
    if selector.entity_ids:
        return _resolve_explicit(selector.entity_ids, snapshot)
    if selector.is_whole_house:
        return _matched(snapshot.entities.values(), selector, None)
    # The caller's own room comes from its key. No field of the selector can stand in for it.
    areas = (
        _own_room(client, snapshot)
        if selector.area is None
        else _areas_called(selector.area, snapshot)
    )
    if not areas:
        return Resolution(ResolutionStatus.UNKNOWN_AREA)
    inside = (entity for entity in snapshot.entities.values() if entity.area_id in areas)
    return _matched(inside, selector, next(iter(areas)) if len(areas) == 1 else None)


def _resolve_explicit(entity_ids: Sequence[EntityId], snapshot: HouseSnapshot) -> Resolution:
    wanted = tuple(dict.fromkeys(entity_ids))
    unknown = tuple(entity_id for entity_id in wanted if entity_id not in snapshot.entities)
    if unknown:
        return Resolution(ResolutionStatus.UNKNOWN_ENTITY, unknown_ids=unknown)
    found = tuple(snapshot.entities[entity_id] for entity_id in sorted(wanted))
    return Resolution(ResolutionStatus.MATCHED, found)


def _matched(
    candidates: Iterable[Entity], selector: TargetSelector, area_id: AreaId | None
) -> Resolution:
    """Keep every candidate that fits the selector's domain and name. All of them, always."""
    domain = None if selector.domain is None else _folded(selector.domain)
    name = None if selector.name is None else _folded(selector.name)
    found = sorted(
        (
            entity
            for entity in candidates
            if domain in (None, entity.domain) and (name is None or name in _names_of(entity))
        ),
        key=lambda entity: entity.entity_id,
    )
    status = ResolutionStatus.MATCHED if found else ResolutionStatus.NO_MATCH
    return Resolution(status, tuple(found), area_id)


def _own_room(client: Client, snapshot: HouseSnapshot) -> frozenset[AreaId]:
    """The caller's area, if it has one and the house still knows it. Never a wider search."""
    if client.area is None or client.area not in snapshot.areas:
        return frozenset()
    return frozenset({client.area})


def _passes(entity: Entity, domain: str | None, areas: frozenset[AreaId] | None) -> bool:
    """Whether the entity is of the domain, and in one of the areas, a search is limited to."""
    return domain in (None, entity.domain) and (areas is None or entity.area_id in areas)


def _area_filter(text: str | None, snapshot: HouseSnapshot) -> frozenset[AreaId] | None:
    """The areas a search is limited to; None when it is not limited to any."""
    if text is None or text == ALL_AREAS:
        return None
    return _areas_called(text, snapshot)


def _areas_called(text: str, snapshot: HouseSnapshot) -> frozenset[AreaId]:
    """Every area that goes by `text`: its name or one of its aliases, in any case.

    Usually one. Two rooms may share an alias ("upstairs"); then both are meant. An area's id is
    looked at only when nothing is CALLED `text`: Home Assistant keeps an area's id when the area
    is renamed, so the id of a room that became the guest room can be the name of the new study,
    and whoever asks for the study must not get the guest room with it.
    """
    wanted = _folded(text)
    areas = snapshot.areas.values()
    called = frozenset(area.area_id for area in areas if wanted in _names_of_area(area))
    return called or frozenset(area.area_id for area in areas if wanted == _folded(area.area_id))


def _score(query: str, entity: Entity, snapshot: HouseSnapshot) -> int:
    """How well `query` (already folded) describes the entity; `_NO_MATCH` when it does not."""
    if not query:
        return _WORDS  # Nothing was asked for by name: whatever was handed in matches alike.
    names = _names_of(entity)
    if query in names:
        return _EXACT
    if any(name.startswith(query) for name in names):
        return _PREFIX
    if any(query in name for name in names):
        return _WITHIN
    area = snapshot.areas.get(entity.area_id) if entity.area_id is not None else None
    area_names = _names_of_area(area) if area is not None else ()
    described = " ".join((*names, *area_names, entity.domain.replace("_", " ")))
    return _WORDS if all(word in described for word in query.split()) else _NO_MATCH


def _names_of(entity: Entity) -> tuple[str, ...]:
    return tuple(_folded(name) for name in (entity.name, *entity.aliases))


def _names_of_area(area: Area) -> tuple[str, ...]:
    return tuple(_folded(name) for name in (area.name, *area.aliases))


def _folded(text: str) -> str:
    """Fold case and white space, so that "Living  Room" and "living room" compare equal."""
    return " ".join(text.casefold().split())

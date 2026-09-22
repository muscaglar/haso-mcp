"""From what a person said to concrete entities: target resolution and entity search.

Both are pure functions of a `HouseSnapshot` and apply no permission: policy runs afterwards.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace

from haso_house.domain import (
    ALL_AREAS,
    ActionKind,
    Area,
    AreaId,
    Client,
    Entity,
    EntityId,
    FindRequest,
    FindResult,
    HouseSnapshot,
    Resolution,
    ResolutionStatus,
    TargetSelector,
    folded,
)
from haso_house.ports import Clock, LogEvent, MetricName, SpanName, Telemetry
from haso_house.service_table import domains_of

_EXACT = 4
"""The query IS a name or an alias of the entity."""

_PREFIX = 3
"""A name or an alias starts with the query."""

_WITHIN = 2
"""The query appears, as it was said, inside a name or an alias."""

_WORDS = 1
"""Every word of the query appears somewhere in the entity's names, area or domain."""

_NO_MATCH = 0

_SCENE = "scene"


class TargetResolver:
    """Resolves selectors and searches entities; implements the `TargetLookup` port."""

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        self._clock = clock
        self._telemetry = telemetry

    def resolve(
        self,
        selector: TargetSelector,
        client: Client,
        snapshot: HouseSnapshot,
        *,
        kind: ActionKind | None = None,
    ) -> Resolution:
        """Resolve `selector` to EVERY entity it names, ordered by entity id. Never truncates.

        Explicit ids must all exist and override the rest of the selector. `name` is an exact
        name or alias, in any case. With the `kind` of the action that was asked for, a selector
        that only DESCRIBES (no ids, no domain) means what that action can act on: see `_meant`.
        """
        started = self._clock.monotonic()
        with self._telemetry.span(SpanName.RESOLVER_RESOLVE) as span:
            resolution = _resolve(selector, client, snapshot)
            if kind is not None:
                resolution = _meant(resolution, selector, kind)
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

        `searchable` is what the client may read; `snapshot` only supplies the areas' names.
        Equal matches list the caller's own room first, then go by entity id.
        """
        areas = _area_filter(request.area, snapshot)
        domain = None if request.domain is None else folded(request.domain)
        query = folded(request.query or "")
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
        else snapshot.areas_called(selector.area)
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
    domain = None if selector.domain is None else folded(selector.domain)
    name = None if selector.name is None else folded(selector.name)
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


def _meant(resolution: Resolution, selector: TargetSelector, kind: ActionKind) -> Resolution:
    """Keep, of what a DESCRIPTION matched, the entities an action of `kind` can act on at all.

    A room holds a light's sensors, its firmware `update` and its restart `button`; a plug shown
    as a light shares its name with a `switch`. None of them is what "the kitchen" or the lamp's
    name means, and counted they would cross the entity caps or refuse the whole request.
    Written-out ids and a written-out domain stay as strict as they are. A scene is meant only by
    its name or its domain. When NOTHING is left the matches are handed on as they are, so that
    policy refuses them: dropped, they would read as absent. This only NARROWS, and grants
    nothing: policy asks the service table itself about every entity that is left.
    """
    if selector.entity_ids or selector.domain is not None:
        return resolution
    domains = domains_of(kind)
    if selector.name is None:
        domains = domains - {_SCENE}
    meant = tuple(entity for entity in resolution.entities if entity.domain in domains)
    return replace(resolution, entities=meant) if meant else resolution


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
    return snapshot.areas_called(text)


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
    return tuple(folded(name) for name in (entity.name, *entity.aliases))


def _names_of_area(area: Area) -> tuple[str, ...]:
    return tuple(folded(name) for name in (area.name, *area.aliases))

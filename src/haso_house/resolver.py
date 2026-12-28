"""From what a person said to concrete entities: target resolution and entity search.

Both are pure functions of a `HouseSnapshot` and apply no permission: policy runs afterwards. What
there is not for a client is another matter (`house_known_to`): it is not there to be found.

A name is matched exactly first (in any case and spacing). Only when nothing matches so, the English
singular or plural of a name matches too (`singular_key`, on both sides): "lounge lamps" finds
"Lounge Lamp". That leniency only FINDS: policy then decides on what was found, as on any match.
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
    Routine,
    TargetSelector,
    folded,
    house_known_to,
    may_mean_more,
    singular_key,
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

FILLER_WORDS = frozenset({"my", "your", "our", "the", "a", "this", "that", "of", "host"})
"""Words a search leaves out when it looks for every word: "your IP address" is "IP address".

Only there: a name that holds one of them still matches exactly, by its start or within. A query of
nothing but these words is looked for whole.
"""

_NO_MATCH = 0

_STRICT = _EXACT
"""Added to the level of a query matched as it was said, above every level of a lenient match."""

_SCENE = "scene"


class TargetResolver:
    """Resolves selectors and searches entities; implements the `TargetLookup` port."""

    def __init__(
        self, clock: Clock, telemetry: Telemetry, *, routines: Sequence[Routine] = ()
    ) -> None:
        """`routines` are policy.yaml's: a client that has not one of them has not its script."""
        self._clock = clock
        self._telemetry = telemetry
        self._routines = tuple(routines)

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
        name or alias, in any case; only when no entity has it, its English singular or plural
        (see `_named`). With the `kind` of the action that was asked for, a selector
        that only DESCRIBES (no ids, no domain) means what that action can act on: see `_meant`.
        """
        started = self._clock.monotonic()
        with self._telemetry.span(SpanName.RESOLVER_RESOLVE) as span:
            known = house_known_to(client, snapshot, self._routines)
            resolution = _resolve(selector, client, known)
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
    fitting = [entity for entity in candidates if domain in (None, entity.domain)]
    named = fitting if selector.name is None else _named(fitting, folded(selector.name))
    found = sorted(named, key=lambda entity: entity.entity_id)
    status = ResolutionStatus.MATCHED if found else ResolutionStatus.NO_MATCH
    return Resolution(status, tuple(found), area_id)


def _named(entities: Sequence[Entity], name: str) -> list[Entity]:
    """Every entity that `name` (folded) names: exactly, or else by its English singular key.

    Never both: one exact match among `entities` and the singular key is not used at all, so
    "Lounge Lamps" never pulls in a "Lounge Lamp" beside it. Every entity the key joins is kept,
    as every exact match is: two of them are two targets, never a guess between them. A key that
    `may_mean_more` matches nothing: "lights" is not the one "Light" beside "Under Cabinet Lights".
    """
    exact = [entity for entity in entities if name in _names_of(entity)]
    if exact:
        return exact
    key = singular_key(name)
    keys = [(entity, _keys_of(_names_of(entity))) for entity in entities]
    joined = [entity for entity, its in keys if key in its]
    rest = (k for _, its in keys if key not in its for k in its)
    return [] if may_mean_more(key, rest) else joined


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
    """How well `query` (already folded) describes the entity; `_NO_MATCH` when it does not.

    The text as it was said is scored first, at `_STRICT` above its level. Only when it does not
    match at all are the English singular keys of both sides scored the same way, at the level
    alone: every strict match of any entity outranks every lenient one, so "lights" lists "Under
    Cabinet Lights" before a "Light", and an exact name always comes first.
    """
    if not query:
        return _WORDS  # Nothing was asked for by name: whatever was handed in matches alike.
    names = _names_of(entity)
    area = snapshot.areas.get(entity.area_id) if entity.area_id is not None else None
    area_names = _names_of_area(area) if area is not None else ()
    described = " ".join((*names, *area_names, entity.domain.replace("_", " ")))
    strict = _level(query, names, described)
    if strict != _NO_MATCH:
        return strict + _STRICT
    return _level(singular_key(query), _keys_of(names), singular_key(described))


def _level(query: str, names: Sequence[str], described: str) -> int:
    """The best of the four levels at which `query` matches `names`, or `described` word by word."""
    if query in names:
        return _EXACT
    if any(name.startswith(query) for name in names):
        return _PREFIX
    if any(query in name for name in names):
        return _WITHIN
    words = query.split()
    words = [word for word in words if word not in FILLER_WORDS] or words
    return _WORDS if all(word in described for word in words) else _NO_MATCH


def _names_of(entity: Entity) -> tuple[str, ...]:
    return tuple(folded(name) for name in (entity.name, *entity.aliases))


def _keys_of(names: Sequence[str]) -> tuple[str, ...]:
    return tuple(singular_key(name) for name in names)


def _names_of_area(area: Area) -> tuple[str, ...]:
    return tuple(folded(name) for name in (area.name, *area.aliases))

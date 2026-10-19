"""The house as the registry describes it: entities, areas, states and the immutable snapshot."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import (
    EMPTY_OBJECT,
    AreaId,
    EntityId,
    HaConnectionId,
    JsonObject,
    LabelId,
    entity_domain,
)

UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})
"""State strings that mean "the device is not answering", whatever its domain."""


@dataclass(frozen=True, slots=True)
class EntityRef:
    """The identity of an entity that survives a rename: domain, integration platform, unique id.

    All three are needed: integrations reuse one unique id across domains (a relay's light and its
    power sensor).
    """

    domain: str
    platform: str
    unique_id: str


@dataclass(frozen=True, slots=True)
class Entity:
    """One entity of the house, with Home Assistant's inheritance already applied.

    Attributes:
        area_id: Effective area: the entity's own, else its device's.
        labels: Effective labels: the entity's own plus its device's.
        device_class: None when unknown; rules that key on it treat None as the dangerous case.
        device_id: Opaque; only gives sentence recognition the area of a client's anchor device.
        hidden: `hidden_by` is `user`: the owner hid it. One that Home Assistant hid (a light
            group's member, the switch behind a "show as" light) is not: people still say its
            name. Only the vocabulary reads it, to leave the name out: hiding an entity changes no
            permission.
        entity_category: "config" or "diagnostic": a setting or a health reading, not a thing a
            person names; None for everything else. Only the vocabulary reads it.

    Raises:
        InvalidValueError: `ref` names another domain than `entity_id` does.
    """

    entity_id: EntityId
    ref: EntityRef
    name: str
    area_id: AreaId | None = None
    labels: frozenset[LabelId] = frozenset()
    aliases: tuple[str, ...] = ()
    device_class: str | None = None
    supported_features: int = 0
    device_id: str | None = None
    hidden: bool = False
    entity_category: str | None = None

    def __post_init__(self) -> None:
        if self.ref.domain != entity_domain(self.entity_id):
            raise InvalidValueError(f"{self.entity_id} cannot carry a {self.ref.domain} reference")

    @property
    def domain(self) -> str:
        """The entity's domain (`light`, `cover`, ...)."""
        return entity_domain(self.entity_id)

    def supports(self, feature_bit: int) -> bool:
        """Whether every bit of `feature_bit` is set in `supported_features`."""
        return self.supported_features & feature_bit == feature_bit


@dataclass(frozen=True, slots=True)
class Area:
    """One room or zone of the house."""

    area_id: AreaId
    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EntityState:
    """The state of one entity at one moment; both timestamps are UTC.

    `attributes` are unfiltered: operator-facing code applies the attribute allow-list first.
    """

    entity_id: EntityId
    state: str
    last_changed: datetime
    last_updated: datetime
    attributes: JsonObject = field(default=EMPTY_OBJECT)

    @property
    def is_available(self) -> bool:
        """False when the device behind the entity is not answering."""
        return self.state not in UNAVAILABLE_STATES


# ------------------------------------------------------------------------------------------------
# An immutable picture of the house at one moment.
# ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HouseSnapshot:
    """Registries and states as mirrored from Home Assistant, frozen at `synced_at` (UTC).

    Build one with `HouseSnapshot.build`; `generation` rises by one on every full registry load.
    """

    entities: Mapping[EntityId, Entity]
    areas: Mapping[AreaId, Area]
    states: Mapping[EntityId, EntityState]
    synced_at: datetime
    connection_id: HaConnectionId
    generation: int

    @classmethod
    def build(
        cls,
        *,
        entities: Iterable[Entity],
        areas: Iterable[Area],
        states: Iterable[EntityState],
        synced_at: datetime,
        connection_id: HaConnectionId,
        generation: int = 1,
    ) -> HouseSnapshot:
        """Index the given rows and freeze them."""
        return cls(
            entities=MappingProxyType({entity.entity_id: entity for entity in entities}),
            areas=MappingProxyType({area.area_id: area for area in areas}),
            states=MappingProxyType({state.entity_id: state for state in states}),
            synced_at=synced_at,
            connection_id=connection_id,
            generation=generation,
        )

    def entity(self, entity_id: EntityId) -> Entity | None:
        """Return the entity with this id, or None when the house has no such entity."""
        return self.entities.get(entity_id)

    def state(self, entity_id: EntityId) -> EntityState | None:
        """Return the last known state of an entity, or None when none has been seen."""
        return self.states.get(entity_id)

    def by_ref(self, ref: EntityRef) -> Entity | None:
        """Resolve a rename-proof reference to the entity that carries it today.

        Fails closed: None when no entity, or more than one, carries the reference.
        """
        found = [entity for entity in self.entities.values() if entity.ref == ref]
        return found[0] if len(found) == 1 else None

    def entities_in(self, area_id: AreaId) -> tuple[Entity, ...]:
        """Return every entity whose effective area is `area_id`, ordered by entity id."""
        found = [entity for entity in self.entities.values() if entity.area_id == area_id]
        return tuple(sorted(found, key=lambda entity: entity.entity_id))

    def areas_called(self, text: str) -> frozenset[AreaId]:
        """Every area that goes by `text`: its name or one of its aliases, in any case.

        An area's id counts only when nothing is CALLED `text`: a renamed area keeps its old id,
        which may be another room's name by now.
        """
        wanted = folded(text)
        areas = self.areas.values()
        called = frozenset(
            area.area_id
            for area in areas
            if wanted in {folded(name) for name in (area.name, *area.aliases)}
        )
        return called or frozenset(a.area_id for a in areas if wanted == folded(a.area_id))

    def with_state(self, state: EntityState) -> HouseSnapshot:
        """Return a copy in which one entity's state is replaced; registries are shared."""
        states = dict(self.states)
        states[state.entity_id] = state
        return HouseSnapshot(
            entities=self.entities,
            areas=self.areas,
            states=MappingProxyType(states),
            synced_at=self.synced_at,
            connection_id=self.connection_id,
            generation=self.generation,
        )


def folded(text: str) -> str:
    """Fold case and white space, so that "Living  Room" and "living room" compare equal."""
    return " ".join(text.casefold().split())

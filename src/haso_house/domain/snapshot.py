"""An immutable picture of the house at one moment."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from haso_house.domain.entities import Area, Entity, EntityRef, EntityState
from haso_house.domain.ids import AreaId, EntityId, HaConnectionId


@dataclass(frozen=True, slots=True)
class HouseSnapshot:
    """Registries and states as mirrored from Home Assistant, frozen at `synced_at`.

    Resolution and policy are pure functions of a snapshot, which is what makes "the ids that were
    checked are the ids that are executed" provable: both steps read the same object. Build one
    with `HouseSnapshot.build`.

    Attributes:
        entities: Every enabled entity, by entity id.
        areas: Every area, by area id.
        states: Last known state of each entity; an entity may have none yet.
        synced_at: When the registries were last fully loaded (UTC).
        connection_id: The Home Assistant connection the snapshot was loaded over.
        generation: Increases by one on every full registry load.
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

        Fails closed: None when no entity carries the reference, and also when more than one
        does (which Home Assistant's registry rules out, so it would mean a corrupt mirror).
        """
        found = [entity for entity in self.entities.values() if entity.ref == ref]
        return found[0] if len(found) == 1 else None

    def entities_in(self, area_id: AreaId) -> tuple[Entity, ...]:
        """Return every entity whose effective area is `area_id`, ordered by entity id."""
        found = [entity for entity in self.entities.values() if entity.area_id == area_id]
        return tuple(sorted(found, key=lambda entity: entity.entity_id))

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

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

# ------------------------------------------------------------------------------------------------
# Entities, areas and states: the house as the registry describes it.
# ------------------------------------------------------------------------------------------------

UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})
"""State strings that mean "the device is not answering", whatever its domain."""


@dataclass(frozen=True, slots=True)
class EntityRef:
    """The identity of an entity that survives a rename: domain, integration platform, unique id.

    An entity id is a label the owner may change in the user interface. Every rule that must keep
    holding after a rename (the NEVER list, witness pins, shared sets, routines) names its entity
    by `EntityRef`, never by entity id.

    All three parts are needed. Home Assistant's registry key is (domain, platform, unique_id),
    and many integrations reuse one unique id across domains (a relay's light and its power
    sensor), so a reference without the domain could silently point at the wrong entity.
    """

    domain: str
    platform: str
    unique_id: str


@dataclass(frozen=True, slots=True)
class Entity:
    """One entity of the house, with Home Assistant's inheritance already applied.

    Attributes:
        entity_id: Current entity id; may change when the owner renames the entity.
        ref: Rename-proof identity.
        name: Friendly name as spoken by people.
        area_id: EFFECTIVE area: the entity's own area, else its device's, else None.
        labels: EFFECTIVE labels: the entity's own plus its device's.
        aliases: Extra spoken names.
        device_class: Home Assistant device class (`garage`, `blind`, `tv`). None means Home
            Assistant reports none, or the entity has no state yet; rules that depend on a device
            class treat None as the dangerous case (see the NEVER list).
        supported_features: Home Assistant's feature bit mask for the entity's domain.
        device_id: Home Assistant's id of the device the entity belongs to, if any. Opaque. Used
            only to give sentence recognition the area of a client's anchor device.

    Raises:
        InvalidValueError: The reference names another domain than the entity id does.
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
    """The state of one entity at one moment.

    Attributes:
        entity_id: The entity this state belongs to.
        state: Home Assistant's state string (`on`, `off`, `21.5`, `unavailable`).
        attributes: Home Assistant's attributes, unfiltered. Operator-facing code must pass them
            through the attribute allow-list before they leave the server.
        last_changed: When `state` last took a different value (UTC).
        last_updated: When state or attributes were last written (UTC).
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

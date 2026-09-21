"""Entities, areas and states: the house as the registry describes it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, EntityId, LabelId, entity_domain
from haso_house.domain.json_types import EMPTY_OBJECT, JsonObject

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

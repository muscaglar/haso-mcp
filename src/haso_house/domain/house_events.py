"""Events the connection to Home Assistant delivers to the rest of the server."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.entities import EntityState
from haso_house.domain.evidence import EventOrigin
from haso_house.domain.ids import EntityId, HaConnectionId


class RegistryKind(StrEnum):
    """Which registry changed. Any change means the mirror must reload the registries."""

    ENTITY = "entity"
    DEVICE = "device"
    AREA = "area"
    LABEL = "label"


class LinkDownReason(StrEnum):
    """Why the connection ended. Bounded, so it is safe as a metric label."""

    CLOSED_BY_PEER = "closed_by_peer"
    AUTH_REJECTED = "auth_rejected"
    TIMEOUT = "timeout"
    TRANSPORT_ERROR = "transport_error"
    SHUTDOWN = "shutdown"


@dataclass(frozen=True, slots=True)
class StateChanged:
    """An entity's state changed.

    Attributes:
        entity_id: The entity.
        old_state: The state before; None when the entity has just appeared.
        new_state: The state after; None when the entity was removed.
        fired_at: Home Assistant's event time (UTC).
        origin: LOCAL or REMOTE, exactly as Home Assistant reported it. Witness rules need it.
    """

    entity_id: EntityId
    old_state: EntityState | None
    new_state: EntityState | None
    fired_at: datetime
    origin: EventOrigin


@dataclass(frozen=True, slots=True)
class RegistryChanged:
    """An entry of a registry was created, updated or removed."""

    registry: RegistryKind
    fired_at: datetime


@dataclass(frozen=True, slots=True)
class LinkUp:
    """The connection is authenticated and its subscriptions are restored.

    Nothing may actuate until the mirror has reloaded the registries over this connection.
    """

    connection_id: HaConnectionId
    at: datetime


@dataclass(frozen=True, slots=True)
class LinkDown:
    """The connection was lost. Requests fail with `HouseUnavailableError` until `LinkUp`."""

    reason: LinkDownReason
    at: datetime


type HouseEvent = StateChanged | RegistryChanged | LinkUp | LinkDown
"""Everything a `HouseEventSource` listener can receive. Exhaustive: match on the classes."""

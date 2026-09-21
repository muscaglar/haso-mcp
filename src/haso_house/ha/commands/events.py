"""The events the link subscribes to, and how a pushed event becomes a `HouseEvent`.

A non-administrator may subscribe to exactly these event types, which is all the server needs:
state changes (the mirror and the witness watcher) and the four registry updates (the mirror
reloads on any of them).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType

from haso_house.domain.entities import EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.evidence import EventOrigin
from haso_house.domain.house_events import RegistryChanged, RegistryKind, StateChanged
from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.ha.commands.errors import HaDecodeError
from haso_house.ha.commands.json_fields import as_object, text, utc_from_iso
from haso_house.ha.commands.states import entity_id_of, state_from

_STATE_CHANGED = "state_changed"
_REGISTRY_EVENTS: Mapping[str, RegistryKind] = MappingProxyType(
    {
        "entity_registry_updated": RegistryKind.ENTITY,
        "device_registry_updated": RegistryKind.DEVICE,
        "area_registry_updated": RegistryKind.AREA,
        "label_registry_updated": RegistryKind.LABEL,
    }
)


def subscription_frames() -> tuple[JsonObject, ...]:
    """Return one subscription per event type; the link sends them after every (re)connect."""
    return tuple(
        {"type": "subscribe_events", "event_type": event_type}
        for event_type in (_STATE_CHANGED, *_REGISTRY_EVENTS)
    )


def decode_event(frame: JsonObject) -> StateChanged | RegistryChanged | None:
    """Turn a pushed frame into a house event; None when it is not one this server follows.

    Raises:
        HaDecodeError: It IS one of ours but cannot be read. The link drops it and says so.
    """
    event = frame.get("event")
    if frame.get("type") != "event" or not isinstance(event, Mapping):
        return None
    event_type = event.get("event_type")
    if event_type == _STATE_CHANGED:
        return _state_changed(event)
    registry = _REGISTRY_EVENTS.get(event_type) if isinstance(event_type, str) else None
    return None if registry is None else RegistryChanged(registry, _fired_at(event))


def _fired_at(event: JsonObject) -> datetime:
    return utc_from_iso(text(event, "time_fired"), "time_fired")


def _state_changed(event: JsonObject) -> StateChanged:
    data = as_object(event.get("data"), "the event data")
    try:
        entity_id = entity_id_of(data)
        old_state = _state_or_none(data.get("old_state"))
        new_state = _state_or_none(data.get("new_state"))
    except InvalidValueError as error:
        raise HaDecodeError("the event names an entity id this project cannot name") from error
    if any(state is not None and state.entity_id != entity_id for state in (old_state, new_state)):
        raise HaDecodeError("the event carries the state of another entity than it names")
    return StateChanged(entity_id, old_state, new_state, _fired_at(event), _origin(event))


def _state_or_none(value: JsonValue) -> EntityState | None:
    return None if value is None else state_from(value)


def _origin(event: JsonObject) -> EventOrigin:
    # Exactly as reported. A missing or unknown origin is NOT read as LOCAL: only local events
    # count as witness evidence, so a guess here would be a guess in favour of a forged event.
    try:
        return EventOrigin(text(event, "origin").lower())
    except ValueError as error:
        raise HaDecodeError("the event has an origin that is neither LOCAL nor REMOTE") from error

"""The frames of a connection: the authentication exchange, the envelope of a command, events.

Both deployment modes authenticate with the same three frames, and the event types subscribed to
here are ones a non-administrator may have.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import TypeGuard

from haso_house.domain import (
    EntityState,
    EventOrigin,
    InvalidValueError,
    JsonObject,
    JsonValue,
    RegistryChanged,
    RegistryKind,
    StateChanged,
)
from haso_house.ha.commands.json_fields import (
    HaDecodeError,
    as_object,
    entity_id_of,
    state_from,
    text,
    utc_from_iso,
)

# --- the authentication exchange, the same in both deployment modes

SUPERVISOR_CORE_WEBSOCKET = "ws://supervisor/core/websocket"
"""Where a Home Assistant app reaches Core: the Supervisor's proxy. Fixed, never configured."""

_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")


def auth_frame(token: str) -> JsonObject:
    """Return the frame that presents `token`. The only place a credential enters a frame."""
    return {"type": "auth", "access_token": token}


def is_auth_required(frame: JsonObject) -> bool:
    """Whether `frame` is Home Assistant asking for a credential (its first frame)."""
    return frame.get("type") == "auth_required"


def is_auth_ok(frame: JsonObject) -> bool:
    """Whether `frame` says the credential was accepted."""
    return frame.get("type") == "auth_ok"


def is_auth_invalid(frame: JsonObject) -> bool:
    """Whether `frame` says the credential was refused. Its free-text reason is never read."""
    return frame.get("type") == "auth_invalid"


def ha_version(frame: JsonObject) -> str | None:
    """Return the Home Assistant version an authentication frame reports, if it looks like one.

    It goes into a log line, so anything that is not a short version-shaped word is dropped.
    """
    version = frame.get("ha_version")
    if isinstance(version, str) and _VERSION.fullmatch(version):
        return version
    return None


CURRENT_USER: JsonObject = MappingProxyType({"type": "auth/current_user"})
"""Asks whose credential the connection presented. The frame itself carries no credential."""


def credential_privileges(result: JsonValue) -> tuple[bool, bool]:
    """Return `(is_admin, is_owner)` from the reply to `CURRENT_USER`, each read by itself.

    A flag that is missing or is not `true` reads as False, so a reply with only one of them still
    warns. Nothing else of the reply is read: the user's name and id stop here.
    """
    if not isinstance(result, Mapping):
        return False, False
    return result.get("is_admin") is True, result.get("is_owner") is True


# --- the envelope of a command: the id that goes out, the reply that comes back with it

UNKNOWN_ERROR = "unknown_error"
"""The code reported when Home Assistant's own is missing or is not a short code."""

_SHORT_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


@dataclass(frozen=True, slots=True)
class ResultFrame:
    """Home Assistant carried a command out. `result` is whatever the command answers with."""

    message_id: int
    result: JsonValue


@dataclass(frozen=True, slots=True)
class ErrorFrame:
    """Home Assistant refused a command; `code` is its SHORT error code (`not_found`).

    The free-text message next to the code is third-party content and is dropped here, at the edge.
    """

    message_id: int
    code: str


def numbered(frame: JsonObject, message_id: int) -> JsonObject:
    """Return `frame` carrying `message_id`. Home Assistant wants ids strictly increasing."""
    return {**frame, "id": message_id}


def read_reply(frame: JsonObject) -> ResultFrame | ErrorFrame | None:
    """Read a reply to a command; None when `frame` is something else (an event, a pong)."""
    message_id = frame.get("id")
    if frame.get("type") != "result" or not _is_id(message_id):
        return None
    if frame.get("success") is True:
        return ResultFrame(message_id, frame.get("result"))
    return ErrorFrame(message_id, _short_code(frame.get("error")))


def _is_id(value: JsonValue) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _short_code(error: JsonValue) -> str:
    code = error.get("code") if isinstance(error, Mapping) else None
    if isinstance(code, str) and _SHORT_CODE.fullmatch(code):
        return code
    return UNKNOWN_ERROR


# --- events: what the link subscribes to, and how a pushed event becomes a `HouseEvent`

_STATE_CHANGED = "state_changed"
_REGISTRY_EVENTS: Mapping[str, RegistryKind] = MappingProxyType(
    {
        "entity_registry_updated": RegistryKind.ENTITY,
        "device_registry_updated": RegistryKind.DEVICE,
        "area_registry_updated": RegistryKind.AREA,
        "label_registry_updated": RegistryKind.LABEL,
    }
)
_DESCRIPTIVE: Mapping[RegistryKind, frozenset[str]] = MappingProxyType(
    {
        RegistryKind.ENTITY: frozenset(
            {
                "capabilities",
                "icon",
                "original_icon",
                "original_name",
                "supported_features",
                "translation_key",
                "unit_of_measurement",
            }
        ),
        RegistryKind.DEVICE: frozenset(
            {
                "configuration_url",
                "hw_version",
                "manufacturer",
                "model",
                "model_id",
                "serial_number",
                "sw_version",
            }
        ),
    }
)
"""The fields no permission is read from, and which Home Assistant changes by itself: an Apple TV
gives its entity another `supported_features` each time it connects. A device class is not among
them: it can turn a blind into a garage door. Nor are the options: they name the switch behind a
"Show as light", whose labels hold for the light."""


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
    if registry is None:
        return None
    return RegistryChanged(registry, _fired_at(event), _describes_only(registry, event))


def _describes_only(registry: RegistryKind, event: JsonObject) -> bool:
    """Whether an update names what it changed, and all of it is `_DESCRIPTIVE`. Else False."""
    data = event.get("data")
    if not isinstance(data, Mapping) or data.get("action") != "update":
        return False
    changes = data.get("changes")  # the old value of every field that changed, by its name
    known = _DESCRIPTIVE.get(registry, frozenset())
    return isinstance(changes, Mapping) and bool(changes) and known.issuperset(changes)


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

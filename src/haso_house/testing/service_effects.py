"""What each service of the frozen table does to an entity in the in-memory house.

A deliberately small imitation of Home Assistant, enough for "act, then read it back" tests. The
service data keys are Home Assistant's own field names, which the service table must produce
anyway: `brightness_pct`, `volume_level`, `is_volume_muted`, `temperature`, `hvac_mode`,
`position`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.domain.services import HouseService

_S = HouseService

_STATE_AFTER: Mapping[HouseService, str] = {
    _S.LIGHT_TURN_ON: "on",
    _S.LIGHT_TURN_OFF: "off",
    _S.MEDIA_PLAY: "playing",
    _S.MEDIA_PAUSE: "paused",
    _S.MEDIA_STOP: "idle",
    _S.COVER_OPEN: "open",
    _S.COVER_CLOSE: "closed",
    _S.VACUUM_START: "cleaning",
    _S.VACUUM_RETURN_TO_BASE: "returning",
}

_ATTRIBUTE_OF: Mapping[str, str] = {
    "volume_level": "volume_level",
    "is_volume_muted": "is_volume_muted",
    "temperature": "temperature",
    "position": "current_position",
}

_FULL_BRIGHTNESS = 255
_PERCENT = 100


def state_after(service: HouseService, data: JsonObject, current: str, at: datetime) -> str:
    """Return the state an entity is in once `service` has run on it."""
    if service is _S.SCENE_TURN_ON:
        return at.isoformat()
    if service is _S.CLIMATE_SET_HVAC_MODE:
        return str(data.get("hvac_mode", current))
    if service is _S.COVER_SET_POSITION:
        position = data.get("position")
        return "open" if isinstance(position, int | float) and position > 0 else "closed"
    return _STATE_AFTER.get(service, current)


def attributes_after(data: JsonObject, current: JsonObject) -> dict[str, JsonValue]:
    """Return the entity's attributes once service data has been applied to them."""
    attributes = dict(current)
    for key, value in data.items():
        if key in _ATTRIBUTE_OF:
            attributes[_ATTRIBUTE_OF[key]] = value
    percent = data.get("brightness_pct")
    if isinstance(percent, int | float):
        attributes["brightness"] = round(percent * _FULL_BRIGHTNESS / _PERCENT)
    return attributes

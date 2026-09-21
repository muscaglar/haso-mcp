"""The reviewed service table, written out by hand and independently of the code under test."""

from __future__ import annotations

from haso_house.domain.actions import ActionKind
from haso_house.domain.json_types import JsonValue
from haso_house.domain.services import HouseService

K = ActionKind
S = HouseService

SUPPORTED: list[tuple[ActionKind, str, float | str | None, HouseService, dict[str, JsonValue]]] = [
    (K.TURN_ON, "light", None, S.LIGHT_TURN_ON, {}),
    (K.TURN_ON, "scene", None, S.SCENE_TURN_ON, {}),
    (K.TURN_OFF, "light", None, S.LIGHT_TURN_OFF, {}),
    (K.SET_BRIGHTNESS, "light", 35, S.LIGHT_TURN_ON, {"brightness_pct": 35.0}),
    (K.SET_TEMPERATURE, "climate", 20.5, S.CLIMATE_SET_TEMPERATURE, {"temperature": 20.5}),
    (K.SET_HVAC_MODE, "climate", "heat", S.CLIMATE_SET_HVAC_MODE, {"hvac_mode": "heat"}),
    (K.SET_VOLUME, "media_player", 40, S.MEDIA_VOLUME_SET, {"volume_level": 0.4}),
    (K.MUTE, "media_player", None, S.MEDIA_VOLUME_MUTE, {"is_volume_muted": True}),
    (K.UNMUTE, "media_player", None, S.MEDIA_VOLUME_MUTE, {"is_volume_muted": False}),
    (K.MEDIA_PLAY, "media_player", None, S.MEDIA_PLAY, {}),
    (K.MEDIA_PAUSE, "media_player", None, S.MEDIA_PAUSE, {}),
    (K.MEDIA_STOP, "media_player", None, S.MEDIA_STOP, {}),
    (K.MEDIA_NEXT, "media_player", None, S.MEDIA_NEXT, {}),
    (K.MEDIA_PREVIOUS, "media_player", None, S.MEDIA_PREVIOUS, {}),
    (K.OPEN, "cover", None, S.COVER_OPEN, {}),
    (K.CLOSE, "cover", None, S.COVER_CLOSE, {}),
    (K.STOP, "cover", None, S.COVER_STOP, {}),
    (K.SET_POSITION, "cover", 50, S.COVER_SET_POSITION, {"position": 50.0}),
    (K.START, "vacuum", None, S.VACUUM_START, {}),
    (K.RETURN_TO_BASE, "vacuum", None, S.VACUUM_RETURN_TO_BASE, {}),
]
"""The whole reviewed table, with a value each kind accepts. Anything else is unsupported."""

DATA_PAIRS = [(kind, domain) for kind, domain, _, _, data in SUPPORTED if data]
"""The rows that carry service data, which is where a range or a field name can be got wrong."""

PLAIN_PAIRS = [(kind, domain) for kind, domain, _, _, data in SUPPORTED if not data]
"""The rows whose service takes no data at all."""

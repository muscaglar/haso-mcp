"""The codec between this project's typed requests and Home Assistant's WebSocket frames.

This package is the ONLY production code that contains Home Assistant command strings; a meta-test
enforces it. Everything in it is a pure function over JSON-shaped values: nothing here touches a
socket, a clock or telemetry, so every frame the server can emit is visible, and testable, in one
place.

    frames       the authentication exchange, the envelope of a command, events
    requests     `encode`: a typed request becomes frames (and refuses what policy never approved)
    replies      `decode`: results become domain values (recognition, recorder, system log)
    registries   the registries, merged the way Home Assistant inherits areas and labels
    json_fields  checked readers over third-party JSON (fields, times, states) and their error
"""

from haso_house.ha.commands.frames import (
    SUPERVISOR_CORE_WEBSOCKET,
    UNKNOWN_ERROR,
    ErrorFrame,
    ResultFrame,
    auth_frame,
    decode_event,
    ha_version,
    is_auth_invalid,
    is_auth_ok,
    is_auth_required,
    numbered,
    read_reply,
    subscription_frames,
)
from haso_house.ha.commands.json_fields import UNDECODABLE_REPLY, HaDecodeError
from haso_house.ha.commands.replies import decode
from haso_house.ha.commands.requests import CODEC_REFUSED_REQUEST, HaEncodeError, encode, follow_up

__all__ = [
    "CODEC_REFUSED_REQUEST",
    "SUPERVISOR_CORE_WEBSOCKET",
    "UNDECODABLE_REPLY",
    "UNKNOWN_ERROR",
    "ErrorFrame",
    "HaDecodeError",
    "HaEncodeError",
    "ResultFrame",
    "auth_frame",
    "decode",
    "decode_event",
    "encode",
    "follow_up",
    "ha_version",
    "is_auth_invalid",
    "is_auth_ok",
    "is_auth_required",
    "numbered",
    "read_reply",
    "subscription_frames",
]

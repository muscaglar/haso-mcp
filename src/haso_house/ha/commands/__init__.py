"""The codec between this project's typed requests and Home Assistant's WebSocket frames.

The ONLY production code with Home Assistant command strings (a meta-test enforces it), and all of
it pure functions over JSON-shaped values: no socket, no clock, no telemetry.
"""

from haso_house.ha.commands.frames import (
    CURRENT_USER,
    SUPERVISOR_CORE_WEBSOCKET,
    UNKNOWN_ERROR,
    ErrorFrame,
    ResultFrame,
    auth_frame,
    credential_privileges,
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
    "CURRENT_USER",
    "SUPERVISOR_CORE_WEBSOCKET",
    "UNDECODABLE_REPLY",
    "UNKNOWN_ERROR",
    "ErrorFrame",
    "HaDecodeError",
    "HaEncodeError",
    "ResultFrame",
    "auth_frame",
    "credential_privileges",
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

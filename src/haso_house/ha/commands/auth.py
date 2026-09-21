"""The authentication exchange, which is the same in both deployment modes.

Home Assistant opens every connection by asking for a credential; the client answers with an
access token; Home Assistant accepts or refuses. A long-lived token against Home Assistant itself
(`standalone`) and the Supervisor token against the Supervisor's Core proxy (`supervisor`) use the
same three frames. Only the address and the token differ; the link picks them by its mode.
"""

from __future__ import annotations

import re

from haso_house.domain.json_types import JsonObject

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

    The value goes into a log line, so anything that is not a short version-shaped word is
    dropped rather than trusted.
    """
    version = frame.get("ha_version")
    if isinstance(version, str) and _VERSION.fullmatch(version):
        return version
    return None

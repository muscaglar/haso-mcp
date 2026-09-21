"""The envelope of a command frame: the id that goes out, and the reply that comes back with it.

The link numbers every command and pairs each reply with its asker. How a number is written into
a frame, and how a reply says "done" or "refused", is Home Assistant's format and lives here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeGuard

from haso_house.domain.json_types import JsonObject, JsonValue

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
    """Home Assistant refused a command.

    Attributes:
        message_id: The command it answers.
        code: Home Assistant's SHORT error code (`not_found`, `unauthorized`). The free-text
            message next to it is third-party content and is dropped here, at the edge.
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

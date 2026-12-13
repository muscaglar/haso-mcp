"""Speaking in another room: the one line a client asks to be said, and the limits it is held to.

The owner's ONE Home Assistant script decides how a sentence is said; this server only starts it,
with two variables it checked. A sentence is said as it was asked or not at all, so what cannot be
said is refused here, never cleaned away. The request that starts the script, `StartSpeechScript`,
is in `ha_messages` with the rest of the closed set.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from haso_house.domain.errors import InvalidValueError

MAX_SPOKEN_TEXT_LENGTH = 200
MAX_ROOM_NAME_LENGTH = 40
SCRIPT_DOMAIN = "script"

_SPACE_SEPARATOR = "Zs"


def spoken_line(text: str) -> str:
    """`text` as ONE line to be said aloud: every run of spaces is one space, the ends trimmed.

    Raises:
        InvalidValueError: A control character or a line break (a tab too), an invisible format
            character (zero-width, a direction override), or nothing left to say.
    """
    if not all(ch.isprintable() or unicodedata.category(ch) == _SPACE_SEPARATOR for ch in text):
        raise InvalidValueError("must be one line of printable characters")
    line = " ".join(text.split())
    if not line:
        raise InvalidValueError("must not be blank")
    return line


def is_spoken_line(text: str, most: int) -> bool:
    """Whether `text` is already ONE line as `spoken_line` leaves it, of 1 to `most` characters."""
    try:
        return text == spoken_line(text) and len(text) <= most
    except InvalidValueError:
        return False


@dataclass(frozen=True, slots=True)
class SayInRoomRequest:
    """The arguments of `say_in_room`: a room as the client named it, and the clean line to say.

    Whether `room` is one household.yaml names is the use case's call. Clean `text` with
    `spoken_line` first.

    Raises:
        InvalidValueError: A room that is not 1 to `MAX_ROOM_NAME_LENGTH` characters long, or a
            text that is not one clean line of 1 to `MAX_SPOKEN_TEXT_LENGTH` characters.
    """

    room: str
    text: str

    def __post_init__(self) -> None:
        if not 0 < len(self.room) <= MAX_ROOM_NAME_LENGTH:
            raise InvalidValueError(f"room must be 1 to {MAX_ROOM_NAME_LENGTH} characters")
        if not is_spoken_line(self.text, MAX_SPOKEN_TEXT_LENGTH):
            raise InvalidValueError(
                f"text must be one printable line of 1 to {MAX_SPOKEN_TEXT_LENGTH} characters"
            )

"""Typed readers over JSON that Home Assistant sent: every field is checked before it is used.

A REQUIRED reader raises `HaDecodeError`, naming the field and never its content. An OPTIONAL
reader answers None (or nothing) for a field that is absent, null or of another type, because an
optional field Home Assistant left out is not an error.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.ha.commands.errors import HaDecodeError


def as_object(value: JsonValue, what: str) -> JsonObject:
    """Return `value` as a JSON object.

    Raises:
        HaDecodeError: It is anything else.
    """
    if isinstance(value, Mapping):
        return value
    raise HaDecodeError(f"{what} is not an object")


def as_list(value: JsonValue, what: str) -> Sequence[JsonValue]:
    """Return `value` as a JSON array.

    Raises:
        HaDecodeError: It is anything else (a string is not an array).
    """
    if isinstance(value, Sequence) and not isinstance(value, str):
        return value
    raise HaDecodeError(f"{what} is not a list")


def text(source: JsonObject, key: str) -> str:
    """Return the string under `key`.

    Raises:
        HaDecodeError: The key is absent or does not hold a string.
    """
    value = source.get(key)
    if isinstance(value, str):
        return value
    raise HaDecodeError(f"the field {key!r} is missing or is not text")


def optional_text(source: JsonObject | None, key: str) -> str | None:
    """Return the non-empty string under `key`, or None."""
    value = None if source is None else source.get(key)
    return value if isinstance(value, str) and value else None


def texts(source: JsonObject, key: str) -> tuple[str, ...]:
    """Return the strings of the array under `key`; anything else in it is left out."""
    value = source.get(key)
    if isinstance(value, str) or not isinstance(value, Sequence):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def required_texts(source: JsonObject, key: str) -> tuple[str, ...]:
    """Return the array of strings under `key`, for a field that must never be guessed empty.

    Raises:
        HaDecodeError: The key is absent, or holds anything but an array of strings.
    """
    items = as_list(source.get(key), f"the field {key!r}")
    found = tuple(item for item in items if isinstance(item, str))
    if len(found) != len(items):
        raise HaDecodeError(f"the field {key!r} holds something that is not text")
    return found


def optional_number(source: JsonObject, key: str) -> float | None:
    """Return the number under `key` (a JSON boolean is not a number), or None."""
    value = source.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def utc_from_iso(value: str, what: str) -> datetime:
    """Parse an ISO 8601 time WITH an offset, as Home Assistant writes them, into UTC.

    Raises:
        HaDecodeError: Not a time, or a time without an offset (it could mean any moment).
    """
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise HaDecodeError(f"{what} has no time zone")
        return moment.astimezone(UTC)
    except (ValueError, OverflowError) as error:  # overflow: year 1 with an offset, and the like
        raise HaDecodeError(f"{what} is not a time") from error


def utc_from_seconds(source: JsonObject, key: str) -> datetime:
    """Read the Unix time (in seconds) under `key`, as the recorder writes them, into UTC.

    Raises:
        HaDecodeError: The key holds no number, or one no calendar can express.
    """
    seconds = optional_number(source, key)
    if seconds is None:
        raise HaDecodeError(f"the field {key!r} is missing or is not a number")
    try:
        return datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, ValueError, OSError) as error:
        raise HaDecodeError(f"the field {key!r} is not a time") from error

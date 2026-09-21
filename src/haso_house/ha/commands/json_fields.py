"""Typed readers over JSON that Home Assistant sent, and the error they raise.

Every field is checked before it is used. A REQUIRED reader raises `HaDecodeError`, naming the
field and never its content: replies are third-party data and must not travel in exception
messages or logs. An OPTIONAL reader answers None (or nothing) for a field that is absent, null
or of another type, because an optional field Home Assistant left out is not an error.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from haso_house.domain import (
    EMPTY_OBJECT,
    EntityId,
    EntityState,
    InvalidValueError,
    JsonObject,
    JsonValue,
    frozen_object,
    parse_entity_id,
)
from haso_house.ports import HouseError

UNDECODABLE_REPLY = "undecodable_reply"
"""The short code a caller of the link sees when a reply could not be decoded."""


class HaDecodeError(HouseError):
    """Home Assistant sent something that cannot be turned into a domain value.

    The message names the field that was wrong and never its content: replies are third-party
    data and must not travel in exception messages or logs.
    """


def as_object(value: JsonValue, what: str) -> JsonObject:
    """Return `value` as a JSON object, or raise `HaDecodeError`."""
    if isinstance(value, Mapping):
        return value
    raise HaDecodeError(f"{what} is not an object")


def as_list(value: JsonValue, what: str) -> Sequence[JsonValue]:
    """Return `value` as a JSON array (a string is not one), or raise `HaDecodeError`."""
    if isinstance(value, Sequence) and not isinstance(value, str):
        return value
    raise HaDecodeError(f"{what} is not a list")


def text(source: JsonObject, key: str) -> str:
    """Return the string under `key`, or raise `HaDecodeError`."""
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

    Raises `HaDecodeError` when the key is absent or holds anything but an array of strings.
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

    A time without an offset could mean any moment, so it raises `HaDecodeError` like a non-time.
    """
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            raise HaDecodeError(f"{what} has no time zone")
        return moment.astimezone(UTC)
    except (ValueError, OverflowError) as error:  # overflow: year 1 with an offset, and the like
        raise HaDecodeError(f"{what} is not a time") from error


def utc_from_seconds(source: JsonObject, key: str) -> datetime:
    """Read the Unix time (in seconds) under `key`, as the recorder writes them, into UTC."""
    seconds = optional_number(source, key)
    if seconds is None:
        raise HaDecodeError(f"the field {key!r} is missing or is not a number")
    try:
        return datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, ValueError, OSError) as error:
        raise HaDecodeError(f"the field {key!r} is not a time") from error


def entity_id_of(source: JsonObject) -> EntityId:
    """Return the entity id a state, an event or a registry entry carries under `entity_id`.

    Raises `InvalidValueError` for an id this project cannot name (see `parse_entity_id`).
    """
    return parse_entity_id(text(source, "entity_id"))


def state_from(value: JsonValue) -> EntityState:
    """Turn one full state object into an `EntityState`. Attributes are kept unfiltered.

    Raises `InvalidValueError` when the state belongs to an entity id this project cannot name.
    """
    source = as_object(value, "a state")
    attributes = source.get("attributes")
    return EntityState(
        entity_id=entity_id_of(source),
        state=text(source, "state"),
        last_changed=utc_from_iso(text(source, "last_changed"), "last_changed"),
        last_updated=utc_from_iso(text(source, "last_updated"), "last_updated"),
        attributes=frozen_object(attributes) if isinstance(attributes, Mapping) else EMPTY_OBJECT,
    )


def states_from(value: JsonValue) -> tuple[EntityState, ...]:
    """Turn the state dump into states.

    A state whose entity id this project cannot name is left out: such an entity can never be
    acted on, and one odd row must not take the whole house offline. A row of the wrong SHAPE
    is different: it means the format changed, and that must be loud (`HaDecodeError`).
    """
    states: list[EntityState] = []
    for row in as_list(value, "the state dump"):
        try:
            states.append(state_from(row))
        except InvalidValueError:
            continue
    return tuple(states)

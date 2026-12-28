"""One JSON object of a tool's arguments, read field by field against the tool's published schema.

`Fields` checks what each schema in `haso_mcp.schemas` promises: an object with no key it does not
list, and fields of the right type, length and range. Every refusal is an `InvalidValueError` whose
text names a field's path and the rule it broke, never a value or an unknown key: the client wrote
both. `haso_mcp.arguments` reads each tool's fields with it and builds the domain request.
"""

from __future__ import annotations

import contextlib
import math
import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import cast

from haso_house.domain import (
    MAX_UTTERANCE_LENGTH,
    EntityId,
    InvalidValueError,
    color_named,
    kelvin_named,
    parse_entity_id,
)

MAX_LANGUAGE_LENGTH = 35
"""Characters: what RFC 5646 has software keep room for. No language tag needs more."""

_HALF_A_CHARACTER = re.compile("[\ud800-\udfff]")
"""A lone surrogate: Python's strings hold one, and no encoding of a text can write it."""


class Fields:
    """One JSON object of arguments, read field by field against its schema.

    Construction refuses a non-object and any key not in `allowed`; every reader raises
    `InvalidValueError`. No reader hands on a text with half of a Unicode character in it, which
    JSON can write: Home Assistant answers a frame that holds one by closing the connection.
    """

    def __init__(self, raw: object, path: str, *allowed: str) -> None:
        if not isinstance(raw, Mapping):
            raise InvalidValueError(f"{path} must be an object")
        self._raw = cast("Mapping[object, object]", raw)
        self.path = path
        if any(key not in allowed for key in self._raw):
            listed = ", ".join(allowed) or "no key at all"
            raise InvalidValueError(f"{path} accepts only: {listed}")

    def has(self, key: str) -> bool:
        """Whether the client sent this field at all."""
        return key in self._raw

    def text(self, key: str, *, least: int = 0, most: int | None = None) -> str:
        """Read a required string whose length is inside `least..most`."""
        value = self._required(key)
        if not isinstance(value, str):
            raise self._broken(key, "must be a string")
        if len(value) < least or (most is not None and len(value) > most):
            raise self._broken(key, f"must be {_span(least, most)} characters long")
        return self._whole(key, value)

    def optional_text(self, key: str, *, most: int | None = None) -> str | None:
        """Read a string that may be absent. An explicit null is a wrong type, not an absence."""
        return self.text(key, most=most) if self.has(key) else None

    def sentence(self, key: str) -> str:
        """Read what a person said: 1 to `MAX_UTTERANCE_LENGTH` characters, not blank."""
        value = self.text(key, least=1, most=MAX_UTTERANCE_LENGTH)
        if not value.strip():
            raise self._broken(key, "must not be blank")
        return value

    def flag(self, key: str) -> bool:
        """Read an optional boolean, false when absent. `0`, `"yes"` and null are wrong types."""
        value = self._raw.get(key, False)
        if not isinstance(value, bool):
            raise self._broken(key, "must be true or false")
        return value

    def integer(
        self, key: str, least: int, most: int | None = None, default: int | None = None
    ) -> int:
        """Read an integer inside `least..most`; without a `default` the field is required."""
        if default is not None and not self.has(key):
            return default
        value = self._required(key)
        if isinstance(value, float) and value.is_integer():
            value = int(value)  # `8.0` is an integer to the published JSON Schema, so here too
        if isinstance(value, bool) or not isinstance(value, int):
            raise self._broken(key, "must be an integer")
        if value < least or (most is not None and value > most):
            raise self._broken(key, f"must be {_span(least, most)}")
        return value

    def choice[E: StrEnum](self, key: str, kind: type[E]) -> E:
        """Read a required member of a closed vocabulary, by its wire value."""
        value = self._required(key)
        for member in kind:
            if isinstance(value, str) and value == member.value:
                return member
        raise self._broken(key, f"must be one of: {', '.join(kind)}")

    def amount_or_word(self, key: str) -> float | str | None:
        """Read an optional string or finite number: NaN compares false with every clamp bound."""
        if not self.has(key):
            return None
        value = self._raw[key]
        if isinstance(value, str):
            return self._whole(key, value)
        amount = _finite(value)
        if amount is None:
            raise self._broken(key, "must be a finite number or a string")
        return amount

    def amount(self, key: str) -> float | None:
        """Read an optional finite number."""
        if not self.has(key):
            return None
        amount = _finite(self._raw[key])
        if amount is None:
            raise self._broken(key, "must be a finite number")
        return amount

    def kelvin(self, key: str) -> float | None:
        """Read an optional colour temperature: a finite number of kelvin, or a word of `WARMTH`."""
        value = self._raw.get(key)
        named = kelvin_named(value) if isinstance(value, str) else None
        if named is not None:
            return float(named)
        if isinstance(value, str):
            raise self._broken(key, "must be kelvin, or one of: warm, neutral, cool")
        return self.amount(key)

    def color(self, key: str) -> tuple[int, int, int] | None:
        """Read an optional colour: a CSS colour name or `#rrggbb`, never black."""
        if not self.has(key):
            return None
        value = self._raw[key]
        found = color_named(value) if isinstance(value, str) else None
        if found is None:
            raise self._broken(key, "must be a colour name such as red, or #rrggbb")
        return found

    def texts(self, key: str, most: int, *, each: int) -> tuple[str, ...]:
        """Read an array of at most `most` strings of 1 to `each` characters; it may be absent."""
        if not self.has(key):
            return ()
        value = self._required(key)
        if not isinstance(value, list | tuple):
            raise self._broken(key, "must be an array of strings")
        items = cast("Sequence[object]", value)
        if len(items) > most:
            raise self._broken(key, f"must hold {_span(0, most)} strings")
        if any(not isinstance(item, str) or not 0 < len(item) <= each for item in items):
            raise self._broken(key, f"must hold strings of {_span(1, each)} characters")
        return tuple(self._whole(key, item) for item in cast("Sequence[str]", items))

    def entity_ids(self, key: str, most: int, *, least: int = 0) -> tuple[EntityId, ...]:
        """Read an array of `least..most` entity ids; with `least=0` it may be absent."""
        if least == 0 and not self.has(key):
            return ()
        value = self._required(key)
        if not isinstance(value, list | tuple):
            raise self._broken(key, "must be an array of entity ids")
        items = cast("Sequence[object]", value)
        if not least <= len(items) <= most:
            raise self._broken(key, f"must hold {_span(least, most)} entity ids")
        return tuple(_entity_id(item, f"{self.path}.{key}[]") for item in items)

    def entity_id(self, key: str) -> EntityId:
        """Read one required entity id."""
        return _entity_id(self._required(key), f"{self.path}.{key}")

    def child(self, key: str, *allowed: str) -> Fields:
        """Read a required nested object that accepts only the `allowed` keys."""
        return Fields(self._required(key), f"{self.path}.{key}", *allowed)

    def _whole(self, key: str, text: str) -> str:
        if _HALF_A_CHARACTER.search(text):
            raise self._broken(key, "must be valid Unicode text")
        return text

    def _required(self, key: str) -> object:
        if key not in self._raw:
            raise self._broken(key, "is required")
        return self._raw[key]

    def _broken(self, key: str, rule: str) -> InvalidValueError:
        return InvalidValueError(f"{self.path}.{key} {rule}")


def _span(least: int, most: int | None) -> str:
    return f"at least {least}" if most is None else f"{least} to {most}"


def _finite(value: object) -> float | None:
    """`value` when it is a finite number, else None: never a flag, text or NaN."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        with contextlib.suppress(OverflowError):  # an integer too large for any float
            if math.isfinite(value):
                return value
    return None


def _entity_id(value: object, path: str) -> EntityId:
    # The domain's own refusal quotes the text it was given, so it is dropped, not re-raised.
    if isinstance(value, str):
        with contextlib.suppress(InvalidValueError):
            return parse_entity_id(value)
    raise InvalidValueError(f"{path} must be an entity id such as light.kitchen_ceiling")

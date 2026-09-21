"""JSON-shaped values: the only untyped data the domain tolerates, and only at its edges."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType

type JsonValue = bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue] | None
"""Anything `json.dumps` accepts. Used for service data, state attributes and envelope detail."""

type JsonObject = Mapping[str, JsonValue]
"""A JSON object. Treat it as read-only: producers freeze it with `frozen_object`."""

EMPTY_OBJECT: JsonObject = MappingProxyType({})
"""A shared, immutable empty object for defaults."""


def frozen_object(value: JsonObject) -> JsonObject:
    """Return a read-only view over a copy of `value`.

    Only the top level is protected. That is enough to stop a holder of a frozen dataclass from
    adding or replacing keys by accident; it is not a security boundary.
    """
    return MappingProxyType(dict(value))

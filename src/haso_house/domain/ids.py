"""Identifier NewTypes and JSON-shaped values: the primitives every other module is built from."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import NewType

from haso_house.domain.errors import InvalidValueError

# ------------------------------------------------------------------------------------------------
# Identifier types. Opaque: nothing parses meaning out of one, except `entity_domain`.
# ------------------------------------------------------------------------------------------------

ClientId = NewType("ClientId", str)
"""The `id` of an entry in clients.yaml; the authenticated principal of every request."""

EntityId = NewType("EntityId", str)
"""A Home Assistant entity id such as `light.kitchen_ceiling`. It can be renamed by the owner."""

AreaId = NewType("AreaId", str)
"""A Home Assistant area registry id such as `kitchen`."""

LabelId = NewType("LabelId", str)
"""A Home Assistant label registry id such as `critical_power`."""

RoutineId = NewType("RoutineId", str)
"""The name of a routine declared in policy.yaml, such as `goodnight`."""

SessionId = NewType("SessionId", str)
"""A client-chosen conversation session id. Only meaningful together with the `ClientId`."""

RequestId = NewType("RequestId", str)
"""One inbound request, minted by the adapter and bound to every log line it causes."""

DecisionId = NewType("DecisionId", str)
"""One policy evaluation. Links the decision, the execution and the audit records."""

ChallengeId = NewType("ChallengeId", str)
"""One pending confirmation. Unguessable, single use, minted by the challenge ledger."""

OutboxItemId = NewType("OutboxItemId", str)
"""One queued announcement."""

SceneId = NewType("SceneId", str)
"""One agent scene: minted when a scene is first saved, kept when it is replaced, and what the
command line deletes it by. Opaque, and never what anybody called the scene."""

IdempotencyKey = NewType("IdempotencyKey", str)
"""A client-chosen key that makes a repeated actuation request safe to re-send."""

ArgsDigest = NewType("ArgsDigest", str)
"""Hex SHA-256 of a tool's canonical arguments (see `args_digest`)."""

PolicyHash = NewType("PolicyHash", str)
"""Hex digest of everything a decision depended on; equal hashes mean an unchanged decision."""

KeyHash = NewType("KeyHash", str)
"""Hex SHA-256 of an API key. The only form in which a key is ever stored or compared."""

HaConnectionId = NewType("HaConnectionId", str)
"""One authenticated connection to Home Assistant; changes on every reconnect."""

_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


def parse_entity_id(text: str) -> EntityId:
    """Validate `text` as one concrete entity id: no wildcard, no `all`, no upper case.

    Raises:
        InvalidValueError: `text` is not `<domain>.<object_id>` in lower-case ASCII.
    """
    if not _ENTITY_ID.fullmatch(text):
        raise InvalidValueError(f"not an entity id: {text!r}")
    return EntityId(text)


def entity_domain(entity_id: EntityId) -> str:
    """Return the domain part of an entity id (`light` for `light.kitchen_ceiling`)."""
    return entity_id.partition(".")[0]


# ------------------------------------------------------------------------------------------------
# JSON-shaped values: the only untyped data the domain tolerates, and only at its edges.
# ------------------------------------------------------------------------------------------------

type JsonValue = bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue] | None
"""Anything `json.dumps` accepts. Used for service data, state attributes and envelope detail."""

type JsonObject = Mapping[str, JsonValue]
"""A JSON object. Treat it as read-only: producers freeze it with `frozen_object`."""

EMPTY_OBJECT: JsonObject = MappingProxyType({})
"""A shared, immutable empty object for defaults."""


def frozen_object(value: JsonObject) -> JsonObject:
    """Return a read-only view over a copy of `value`; only the top level is protected."""
    return MappingProxyType(dict(value))

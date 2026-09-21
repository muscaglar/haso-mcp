"""Identifier types.

Each identifier is a `NewType` over `str`, so the type checker refuses a client id where an entity
id is expected while the run-time cost stays zero. Identifiers are opaque: nothing may parse meaning
out of one, with the single exception of `entity_domain`, because Home Assistant itself defines an
entity id as `<domain>.<object_id>`.
"""

from __future__ import annotations

import re
from typing import NewType

from haso_house.domain.errors import InvalidValueError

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

IdempotencyKey = NewType("IdempotencyKey", str)
"""A client-chosen key that makes a repeated actuation request safe to re-send."""

ArgsDigest = NewType("ArgsDigest", str)
"""Hex SHA-256 of a tool's canonical arguments (see `haso_house.domain.actions.args_digest`)."""

PolicyHash = NewType("PolicyHash", str)
"""Hex digest of everything a decision depended on; equal hashes mean an unchanged decision."""

KeyHash = NewType("KeyHash", str)
"""Hex SHA-256 of an API key. The only form in which a key is ever stored or compared."""

HaConnectionId = NewType("HaConnectionId", str)
"""One authenticated connection to Home Assistant; changes on every reconnect."""

_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


def parse_entity_id(text: str) -> EntityId:
    """Validate `text` as an entity id.

    Wildcards, the word `all`, upper case and anything else Home Assistant would not accept as one
    concrete entity are refused, which is what lets the lower layers promise "explicit ids only".

    Raises:
        InvalidValueError: `text` is not `<domain>.<object_id>` in lower-case ASCII.
    """
    if not _ENTITY_ID.fullmatch(text):
        raise InvalidValueError(f"not an entity id: {text!r}")
    return EntityId(text)


def entity_domain(entity_id: EntityId) -> str:
    """Return the domain part of an entity id (`light` for `light.kitchen_ceiling`)."""
    return entity_id.partition(".")[0]

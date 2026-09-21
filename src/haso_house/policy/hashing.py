"""The policy hash: a fingerprint of everything one decision depended on.

A confirmation takes time: the person walks to the button. When the challenge is confirmed the
server resolves and evaluates the request AGAIN, on a fresh snapshot, and compares the hash of
that evaluation with the one the challenge was bound to. If a label was added, an entity moved,
the client's reach was edited or policy.yaml was reloaded in between, the hashes differ and the
action is refused as `policy_changed`. Equal hashes mean an unchanged decision.

So the hash covers what a decision READS (the policy serial, the client's reach, what the registry
says about each target) and what it PRODUCES (the tier and the exact service calls, clamped data
included). It covers nothing that differs between the first call and its retry: no proof, no
decision id, no request id, no idempotency key. None of those is even a parameter.

Pure: no I/O, no clock, no telemetry. The digest is SHA-256 over canonical JSON, so it is stable
across processes and safe to compare between audit records.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from haso_house.domain.clients import Client
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.ids import PolicyHash
from haso_house.domain.json_types import JsonValue
from haso_house.domain.services import ServiceCall
from haso_house.domain.tiers import Tier

_FORMAT = 1
"""Raised whenever the material below changes shape, so that old and new hashes never collide."""


def policy_hash(
    document_serial: int,
    client: Client,
    entities: Sequence[Entity],
    tier: Tier,
    calls: Sequence[ServiceCall],
) -> PolicyHash:
    """Return the hash a confirmation is bound to.

    The order of `entities`, of `calls` and of the targets inside a call does not matter, because
    a resolver may list the same entities in another order on the second pass; every value does.

    Args:
        document_serial: The serial of the policy document that was applied.
        client: The authenticated caller; its scopes, reach and witness pin are hashed.
        entities: The resolved targets; identity, area, labels and device class are hashed.
        tier: The tier the request was placed in.
        calls: The service calls the decision would make, with their clamped data.
    """
    material: dict[str, JsonValue] = {
        "format": _FORMAT,
        "serial": document_serial,
        "client": _client_material(client),
        "entities": sorted(_canonical(_entity_material(entity)) for entity in entities),
        "tier": tier.value,
        "calls": sorted(_canonical(_call_material(call)) for call in calls),
    }
    return PolicyHash(hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest())


def _canonical(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _ref_material(ref: EntityRef | None) -> JsonValue:
    return None if ref is None else [ref.domain, ref.platform, ref.unique_id]


def _client_material(client: Client) -> JsonValue:
    # Everything about the caller a decision can depend on. Rate limits and the fast-path anchor
    # are left out: neither changes what a request is allowed to do.
    return {
        "id": client.client_id,
        "kind": client.kind.value,
        "scopes": sorted(scope.value for scope in client.scopes),
        "area": client.area,
        "suspended": client.suspended,
        "key_alone_areas": sorted(client.key_alone.areas),
        "key_alone_shared": sorted(
            _canonical(_ref_material(ref)) for ref in client.key_alone.shared
        ),
        "witness_areas": sorted(client.witness_scope.areas),
        "witness_labels": sorted(client.witness_scope.labels),
        "witness_pin": _ref_material(client.witness_pin),
    }


def _entity_material(entity: Entity) -> JsonValue:
    # What scope, tier and the NEVER list read. The device class is here because a cover that
    # loses its class becomes an entry cover. Names, aliases and features decide nothing.
    return {
        "id": entity.entity_id,
        "ref": _ref_material(entity.ref),
        "area": entity.area_id,
        "labels": sorted(entity.labels),
        "device_class": entity.device_class,
    }


def _call_material(call: ServiceCall) -> JsonValue:
    return {
        "service": call.service.dotted,
        "targets": sorted(call.entity_ids),
        "data": {key: _plain(value) for key, value in call.data.items()},
    }


def _plain(value: JsonValue) -> JsonValue:
    # 21 and 21.0 are the same set-point, and must not look like a changed decision.
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value

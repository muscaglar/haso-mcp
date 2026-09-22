"""The two example files are frozen contracts: they say exactly what the Elm Cottage doubles say.

The parsers (`haso_house.keys.parse_clients`, `haso_house.policy.document.parse_policy`) are built
against these files, and their acceptance is "the fixture parses into `elm_clients()` /
`elm_policy()`". So the files must not drift from those objects. This test writes the objects out
in the documented file schema (docs/CONTRACTS.md sections 7 and 8) and compares.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml

from haso_house.domain import ClientEntry, EntityRef, NeverRule, NumericClamp, Routine, key_hash
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    elm_clients,
    elm_policy,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _load(name: str) -> dict[str, Any]:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return cast("dict[str, Any]", yaml.safe_load(text))


def _ref(ref: EntityRef) -> dict[str, str]:
    return {"domain": ref.domain, "platform": ref.platform, "unique_id": ref.unique_id}


def _without_defaults(entry: dict[str, Any]) -> dict[str, Any]:
    # Identity for None and False, so that a clamp's `min: 0` is kept.
    return {
        key: value
        for key, value in entry.items()
        if value is not None and value is not False and value not in ([], {})
    }


def _client(entry: ClientEntry) -> dict[str, Any]:
    client = entry.client
    shared = sorted((_ref(ref) for ref in client.key_alone.shared), key=str)
    key_alone = _without_defaults({"areas": sorted(client.key_alone.areas), "shared": shared})
    witness_scope = _without_defaults(
        {"areas": sorted(client.witness_scope.areas), "labels": sorted(client.witness_scope.labels)}
    )
    return _without_defaults(
        {
            "id": client.client_id,
            "kind": client.kind.value,
            "scopes": sorted(scope.value for scope in client.scopes),
            "area": client.area,
            "keys": [{"sha256": key.sha256} for key in entry.keys],
            "key_alone": key_alone,
            "witness_scope": witness_scope,
            "witness": _ref(client.witness_pin) if client.witness_pin else None,
            "anchor": _ref(client.anchor) if client.anchor else None,
            "announce_from": [{"entity": _ref(source.entity)} for source in client.announce_from],
            "suspended": client.suspended,
        }
    )


def _never(rule: NeverRule) -> dict[str, Any]:
    return _without_defaults(
        {
            "id": rule.rule_id,
            "domain": rule.domain,
            "device_classes": sorted(rule.device_classes),
            "label": rule.label,
            "platform": rule.platform,
            "unique_id": rule.unique_id,
        }
    )


def _clamp(clamp: NumericClamp) -> dict[str, Any]:
    return _without_defaults(
        {
            "id": clamp.clamp_id,
            "action": clamp.kind.value,
            "min": clamp.minimum,
            "max": clamp.maximum,
            "stated_max": clamp.stated_maximum,
            "entity": _ref(clamp.entity) if clamp.entity else None,
        }
    )


def _routine(routine: Routine) -> dict[str, Any]:
    return _without_defaults(
        {
            "id": routine.routine_id,
            "script": _ref(routine.script),
            "say": routine.say,
            "key_alone": routine.key_alone,
        }
    )


def test_the_clients_fixture_says_exactly_what_elm_clients_says() -> None:
    document = elm_clients()
    fixture = _load("elm_clients.yaml")

    assert fixture == {
        "serial": document.serial,
        "clients": [_client(entry) for entry in document.entries],
    }


def test_the_hashes_in_the_clients_fixture_belong_to_the_published_test_keys() -> None:
    hashes = [
        key["sha256"] for client in _load("elm_clients.yaml")["clients"] for key in client["keys"]
    ]

    assert hashes == [
        key_hash(plain)
        for plain in (
            KITCHEN_NODE_KEY,
            KITCHEN_NODE_NEXT_KEY,
            LOUNGE_NODE_KEY,
            LAPTOP_KEY,
            RETIRED_NODE_KEY,
        )
    ]


def test_the_policy_fixture_says_exactly_what_elm_policy_says() -> None:
    policy = elm_policy()
    fixture = _load("elm_policy.yaml")

    assert fixture == {
        "serial": policy.serial,
        "never": [_never(rule) for rule in policy.never],
        "clamps": [_clamp(clamp) for clamp in policy.clamps],
        "routines": [_routine(routine) for routine in policy.routines],
        "audited_scenes": sorted((_ref(ref) for ref in policy.audited_scenes), key=str),
        "soft_confirm": {
            "when_no_wake_word": policy.soft_confirm.when_no_wake_word,
            "when_media_playing": policy.soft_confirm.when_media_playing,
        },
        "challenge_ttl_s": policy.challenge_ttl_s,
    }

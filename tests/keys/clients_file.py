"""Raw clients.yaml content a test can bend: the Elm Cottage file, or small documents of its own.

Everything here is plain data, as `yaml.safe_load` would hand it to the parser. The hashes are
those of throw-away test keys.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, cast

import yaml

from haso_house.domain.client_keys import key_hash

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "elm_clients.yaml"

FIRST_KEY = "elm-first-test-key"
SECOND_KEY = "elm-second-test-key"
THIRD_KEY = "elm-third-test-key"
FIRST_HASH = str(key_hash(FIRST_KEY))
SECOND_HASH = str(key_hash(SECOND_KEY))
THIRD_HASH = str(key_hash(THIRD_KEY))
ALL_HASHES = (FIRST_HASH, SECOND_HASH, THIRD_HASH)

BUTTON = {"domain": "binary_sensor", "platform": "esphome", "unique_id": "elm-kitchen-confirm"}


def elm_raw() -> dict[str, Any]:
    """The content of tests/fixtures/elm_clients.yaml, freshly loaded so a test may change it."""
    return cast("dict[str, Any]", yaml.safe_load(FIXTURE.read_text(encoding="utf-8")))


def voice(client_id: str = "kitchen-node", *hashes: str, **changes: Any) -> dict[str, Any]:
    """One voice client of the kitchen, with `hashes` as its keys and `changes` on top."""
    entry: dict[str, Any] = {
        "id": client_id,
        "kind": "voice",
        "scopes": ["house:act", "house:read", "node:self"],
        "area": "kitchen",
        "keys": [{"sha256": stored} for stored in hashes],
    }
    entry.update(copy.deepcopy(changes))
    return entry


def clients(*entries: dict[str, Any], serial: int = 1) -> dict[str, Any]:
    """A whole document around `entries`."""
    return {"serial": serial, "clients": list(entries)}


def write(path: Path, raw: object) -> Path:
    """Write `raw` as YAML, as an owner's editor would, and return the path."""
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path

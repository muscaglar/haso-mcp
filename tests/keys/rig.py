"""What the key tests stand on: clients.yaml content to bend, what the parser says when it refuses
one, a key source that fails or hangs on demand, and a file system that stops answering.
"""

from __future__ import annotations

import asyncio
import copy
import os
import threading
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from haso_house.domain import ClientId, ClientsDocument, InvalidValueError, key_hash
from haso_house.keys import parse_clients
from haso_house.ports import KeySourceError
from haso_house.testing import elm_clients

# ------------------------------------------------------------------------------------------------
# Raw clients.yaml content a test can bend: small documents of its own, beside the Elm Cottage file.
#
# Everything here is plain data, as `yaml.safe_load` would hand it to the parser. The hashes are
# those of throw-away test keys.
# ------------------------------------------------------------------------------------------------

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "elm_clients.yaml"

FIRST_KEY = "elm-first-test-key"
SECOND_KEY = "elm-second-test-key"
THIRD_KEY = "elm-third-test-key"
FIRST_HASH = str(key_hash(FIRST_KEY))
SECOND_HASH = str(key_hash(SECOND_KEY))
THIRD_HASH = str(key_hash(THIRD_KEY))
ALL_HASHES = (FIRST_HASH, SECOND_HASH, THIRD_HASH)

BUTTON = {"domain": "binary_sensor", "platform": "esphome", "unique_id": "elm-kitchen-confirm"}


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


# ------------------------------------------------------------------------------------------------
# What the parser says when it refuses a document, for the tests that judge its wording.
# ------------------------------------------------------------------------------------------------


def refusal_of(raw: object) -> str:
    """Parse something that must be refused and return what the refusal says, in both forms."""
    with pytest.raises(KeySourceError) as refusal:
        parse_clients(raw)  # type: ignore[arg-type]  # a file can hold anything at all
    assert refusal.value.__cause__ is None
    assert isinstance(refusal.value.__context__, InvalidValueError | None)  # never the validator's
    return f"{refusal.value} {refusal.value!r}"


# ------------------------------------------------------------------------------------------------
# A key source a test can script: edits, failing or hanging loads, and a revoked kitchen node.
# ------------------------------------------------------------------------------------------------

KITCHEN = ClientId("kitchen-node")


def without_the_kitchen(serial: int = 4) -> ClientsDocument:
    """Elm Cottage after its owner deleted the kitchen node's entry."""
    kept = tuple(entry for entry in elm_clients().entries if entry.client.client_id != KITCHEN)
    return ClientsDocument(serial, kept)


class ScriptedSource:
    """A `KeySource` whose fingerprint and load can fail, or hang, independently of each other."""

    def __init__(self, document: ClientsDocument) -> None:
        self.document = document
        self.edits = 0
        self.loads = 0
        self.fingerprint_failures: list[Exception] = []
        self.load_failures: list[Exception] = []
        self.hang = False
        self.cancelled = 0

    async def fingerprint(self) -> str:
        if self.fingerprint_failures:
            raise self.fingerprint_failures.pop(0)
        return f"edit-{self.edits}"

    async def load(self) -> ClientsDocument:
        self.loads += 1
        if self.hang:
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled += 1
        if self.load_failures:
            raise self.load_failures.pop(0)
        return self.document

    def edit(self, document: ClientsDocument) -> None:
        self.document = document
        self.edits += 1


async def outcome_of[ResultT](task: asyncio.Task[ResultT]) -> ResultT:
    """Return what a task that must be over by now came to; a test must fail, never hang."""
    if not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail("the registry is still waiting for its source")
    return task.result()


# ------------------------------------------------------------------------------------------------
# A clients.yaml on a file system that a test can make stop answering, as a wedged mount does.
# ------------------------------------------------------------------------------------------------


class StuckPath(Path):
    """A path whose `stat` and `open` block while `answering` is clear; `asked` counts both."""

    answering: threading.Event
    entered: threading.Event
    asked: int

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        self._wait_for_the_file_system()
        return super().stat(follow_symlinks=follow_symlinks)

    def open(self, *args: Any, **kwargs: Any) -> Any:
        self._wait_for_the_file_system()
        return cast("Any", super().open(*args, **kwargs))

    def _wait_for_the_file_system(self) -> None:
        self.asked += 1
        self.entered.set()
        self.answering.wait(timeout=30)  # a failing test must still come to an end


def stuck_path(path: Path) -> StuckPath:
    """Wrap `path`; it answers until a test clears `answering`."""
    stuck = StuckPath(path)
    stuck.answering, stuck.entered, stuck.asked = threading.Event(), threading.Event(), 0
    stuck.answering.set()
    return stuck

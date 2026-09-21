"""A key source a test can script: edits, failing or hanging loads, and a revoked kitchen node."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.ids import ClientId
from haso_house.testing.elm_cottage import elm_clients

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
        self.load_failures: list[Exception] = []
        self.hang = False
        self.cancelled = 0

    async def fingerprint(self) -> str:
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

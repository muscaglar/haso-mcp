"""Stopping the log's worker thread at a chosen point, as a disk under load would.

A `Hold` is the point where the thread stops; a `Checkpoint` is one it passes. The `at_...`
functions say where the point is. Each runs a callback IN the worker thread, so a test can also
look at the world from there (is the lock held right now?). Every wait has an upper bound, so
that a regression fails instead of hanging.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, Any

import pytest

PATIENCE_S = 5.0
"""How long a held thread waits to be let go, and how long a test waits for it to arrive."""

SOON_S = 1.0
"""Long enough for anything that is not stuck. Shorter than `PATIENCE_S`, so that work which
waits for a held thread is told apart from work that merely took its time."""


class Checkpoint:
    """A point a worker thread passes, which a test can wait for it to arrive at."""

    def __init__(self) -> None:
        self._reached = threading.Event()
        # A thread of its own to wait in: some tests count on every thread of the loop's pool.
        self._waiting = ThreadPoolExecutor(max_workers=1)

    def here(self) -> None:
        """Called by the thread under test: say that it arrived."""
        self._reached.set()

    async def reached(self) -> bool:
        """Wait, WITHOUT blocking the event loop, until a thread has arrived."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._waiting, self._reached.wait, PATIENCE_S)

    def close(self) -> None:
        self._waiting.shutdown(wait=True)


class Hold(Checkpoint):
    """A point a worker thread STOPS at until the test lets it go."""

    def __init__(self) -> None:
        super().__init__()
        self._released = threading.Event()

    def here(self) -> None:
        """Called by the thread under test: say that it arrived, then wait to be let go."""
        super().here()
        self._released.wait(PATIENCE_S)

    def let_go(self) -> None:
        self._released.set()

    def close(self) -> None:
        self.let_go()
        super().close()


def at_fsync(
    monkeypatch: pytest.MonkeyPatch, do: Callable[[], None], *, then_fail: OSError | None = None
) -> None:
    """Run `do` before every `os.fsync`; afterwards the sync fails with `then_fail`, if given."""
    real_fsync = os.fsync

    def fsync(descriptor: int) -> None:
        do()
        if then_fail is not None:
            raise then_fail
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)


def at_rename(monkeypatch: pytest.MonkeyPatch, do: Callable[[], None]) -> None:
    """Run `do` before every rename of a rotation."""
    real_replace = Path.replace

    def replace(self: Path, target: Path) -> Path:
        do()
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace)


def at_open_for_reading(monkeypatch: pytest.MonkeyPatch, do: Callable[[], None]) -> None:
    """Run `do` whenever a worker thread opens a file to read it."""
    real_open = Path.open
    loop_thread = threading.get_ident()

    def opening(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> IO[Any]:
        if mode == "rb" and threading.get_ident() != loop_thread:
            do()
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opening)


def at_decode(monkeypatch: pytest.MonkeyPatch, do: Callable[[], None]) -> None:
    """Run `do` whenever a worker thread turns a line back into JSON."""
    real_loads = json.loads
    loop_thread = threading.get_ident()

    def loads(text: str | bytes) -> Any:
        if threading.get_ident() != loop_thread:
            do()
        return real_loads(text)

    monkeypatch.setattr(json, "loads", loads)


def at_lock(monkeypatch: pytest.MonkeyPatch, do: Callable[[], None]) -> None:
    """Run `do` whenever a worker thread is about to ask for the lock on the audit files."""
    real_flock = fcntl.flock
    loop_thread = threading.get_ident()

    def flock(descriptor: int, operation: int) -> None:
        if threading.get_ident() != loop_thread:
            do()
        real_flock(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", flock)


def sizes_decoded(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of every line a worker thread hands to the JSON decoder from now on."""
    sizes: list[int] = []
    real_loads = json.loads
    loop_thread = threading.get_ident()

    def loads(text: str | bytes) -> Any:
        if threading.get_ident() != loop_thread:
            sizes.append(len(text))
        return real_loads(text)

    monkeypatch.setattr(json, "loads", loads)
    return sizes

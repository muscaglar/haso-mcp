"""The agent scenes file: every scene the server keeps, as ONE JSON document in `data_dir`.

`JsonSceneStore` is the server's `AgentSceneStore`; `read_scenes` and `delete_scene` are the
offline read and the one edit of a command that serves nothing (`haso-mcp scenes`). A change is
written whole: a temporary file is flushed to the disk and renamed over the old one, and then the
directory is flushed too, so that a power cut leaves the old file or the new one and never half of
either. The server and the command take turns through `flock` on a lock file beside it, and each
reads the file again under the lock before it writes. POSIX only.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import threading
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from haso_house.domain import (
    AgentScene,
    InvalidValueError,
    JsonValue,
    SceneId,
    saved_beside,
    scenes_from_wire,
    scenes_to_wire,
    without,
)
from haso_house.ports import SceneStoreError

SCENES_FILE = "agent_scenes.json"
"""The file's name in the server's data directory: written by `serve` and by `scenes delete`."""

LONGEST_FILE = 1024 * 1024
"""Bytes. Forty scenes of thirty-two lights are a tenth of it; a longer file is damage, unread."""

_OWNER_ONLY = 0o600
"""It holds the names people gave their scenes: the server's user alone reads it."""

_UNREADABLE = (OSError, ValueError, RecursionError)
"""What a file that cannot be read or written raises: the disk, the JSON, its nesting, its rules.
`InvalidValueError` is a `ValueError`; a `SceneLimitError` is none of these, and rises as it is."""


class JsonSceneStore:
    """The `AgentSceneStore` over one file. Its directory must exist; the file need not yet.

    File work runs in ONE thread of the store's own, so a hung disk cannot use up the event loop's
    shared thread pool. Every method raises `SceneStoreError`, naming the file and never its text.
    """

    def __init__(self, path: Path) -> None:
        self._file = _SceneFile(path)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scenes-file")

    async def fingerprint(self) -> str:
        """Return modification time, size and inode, or `absent`: any change moves one of them."""
        return await self._on_worker(self._file.fingerprint)

    async def load(self) -> tuple[AgentScene, ...]:
        """Return every scene, in the file's order; none when there is no file yet."""
        return await self._on_worker(self._file.read)

    async def save(
        self, scene: AgentScene, most: int
    ) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        """Keep `scene` in place of the one of its name; return every scene, and the one replaced.

        A caller that stops waiting was told, or tells, that nothing was kept. So the write it left
        behind, which goes on in the thread, stops before it takes the place of the old file.

        Raises:
            SceneLimitError: It is new and `most` are kept already; nothing was written.
        """
        given_up = threading.Event()
        try:
            return await self._on_worker(lambda: self._file.save(scene, most, given_up))
        except asyncio.CancelledError:
            given_up.set()
            raise

    async def delete(self, scene_id: SceneId) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        """Forget one scene; return every scene left, and the one forgotten (None: no such id)."""
        return await self._on_worker(lambda: self._file.delete(scene_id))

    async def _on_worker[ResultT](self, work: Callable[[], ResultT]) -> ResultT:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._worker, _guarded, self._file.path, work)


def read_scenes(path: Path) -> tuple[AgentScene, ...]:
    """Return every scene of the file at `path`. It BLOCKS on the disk: for a command only.

    Raises:
        SceneStoreError: The file exists and cannot be read, or is not a scenes file.
    """
    return _guarded(path, _SceneFile(path).read)


def delete_scene(path: Path, scene_id: SceneId) -> AgentScene | None:
    """Forget one scene of the file at `path`, written whole; None when no scene has that id.

    It BLOCKS on the disk, and waits for the server's own writes: for a command only.

    Raises:
        SceneStoreError: The file cannot be read or written, or is not a scenes file. Nothing
            was changed.
    """
    return _guarded(path, lambda: _SceneFile(path).delete(scene_id))[1]


def _guarded[ResultT](path: Path, work: Callable[[], ResultT]) -> ResultT:
    """Run `work`; whatever the disk or the file's content raises becomes `SceneStoreError`."""
    try:
        return work()
    except _UNREADABLE as error:
        cause = type(error).__name__
    # Raised out here, unchained: a JSON error quotes the file, and the file holds names.
    raise SceneStoreError(f"{path.name} could not be read or written ({cause})")


class _SceneFile:
    """The file, its temporary twin and its lock. Every method BLOCKS on the disk."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._temporary = path.with_name(f".{path.name}.tmp")
        self._lock = path.with_name(f".{path.name}.lock")

    def fingerprint(self) -> str:
        try:
            status = self.path.stat()
        except FileNotFoundError:
            return "absent"
        return f"{status.st_mtime_ns}-{status.st_size}-{status.st_ino}"

    def read(self) -> tuple[AgentScene, ...]:
        """Every scene, all or nothing: a scene that cannot be read refuses the whole file.

        Skipping it would lose it at the next write, which writes back what was read.
        """
        try:
            with self.path.open("rb") as file:
                data = file.read(LONGEST_FILE + 1)
        except FileNotFoundError:
            return ()
        if len(data) > LONGEST_FILE:
            raise InvalidValueError("the scenes file is longer than any scenes file can be")
        return scenes_from_wire(cast("JsonValue", json.loads(data)))

    def save(
        self, scene: AgentScene, most: int, given_up: threading.Event
    ) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        with self._locked():
            kept, replaced = saved_beside(self.read(), scene, most)
            self._write(kept, given_up)
        return kept, replaced

    def delete(self, scene_id: SceneId) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
        with self._locked():
            kept, gone = without(self.read(), scene_id)
            if gone is not None:
                self._write(kept)
        return kept, gone

    def _write(
        self, scenes: tuple[AgentScene, ...], given_up: threading.Event | None = None
    ) -> None:
        """Write the whole file, durably, in place of the old one: never half of it.

        Once `given_up` is set the old file stays: nobody waits for this write any more.
        """
        text = json.dumps(scenes_to_wire(scenes), ensure_ascii=False, indent=2) + "\n"
        descriptor = os.open(self._temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _OWNER_ONLY)
        with os.fdopen(descriptor, "wb") as file:
            file.write(text.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        if given_up is not None and given_up.is_set():
            self._temporary.unlink()
            raise TimeoutError("nobody waits for this write any more")
        self._temporary.replace(self.path)
        directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)  # the rename itself, which a power cut could otherwise undo
        finally:
            os.close(directory)

    @contextmanager
    def _locked(self) -> Generator[None]:
        descriptor = os.open(self._lock, os.O_RDWR | os.O_CREAT, _OWNER_ONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)  # which also gives the lock up

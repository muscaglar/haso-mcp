"""What earlier clients files took away stays away: a key taken out, a client suspended.

clients.yaml says who may call NOW, and any copy of it says so of the day it was made. A file put
back from a backup, or pushed from the machine that had the older copy, gave a lost phone its key
again, and no serial tells it from the owner's own next edit. So the server remembers, in
`client_keys.json` of its `data_dir`, which hashes the file in force held and which were taken
out. Whatever a later file says, such a key opens nothing, and a client that was suspended stays
so until a file with a HIGHER serial lets it back in. No file is refused for it: a file that takes
away must always be taken.

A phone that is found again is given a new key. A key that was taken out by mistake is given back
on the machine (`haso-mcp keys give-back`). The file holds hashes, ids and dates, no key.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
from collections.abc import Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import cast

from haso_house.domain import (
    ClientEntry,
    ClientId,
    ClientsDocument,
    HasoError,
    InvalidValueError,
    KeyHash,
)
from haso_house.ports import Clock, StoreOperation, wait_at_most

KEY_MEMORY_FILE = "client_keys.json"
"""The file's name in the server's data directory: written by `serve` and `keys give-back`."""

MEMORY_TIMEOUT_S = 5.0
"""The longest a load of clients.yaml waits for the memory. A key is out by then either way."""

_FORMAT = 1
_LONGEST_FILE = 4 * 1024 * 1024  # bytes: some twenty thousand keys; a longer file is damage
_OWNER_ONLY = 0o600
_DAMAGED = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError)
"""What the disk raises, and what a file that is not one of ours raises while it is taken apart."""


@dataclass(frozen=True, slots=True)
class TakenOut:
    """Whose key it was, and since when, and since which serial, it opens nothing."""

    client_id: ClientId
    at: datetime
    serial: int


@dataclass(frozen=True, slots=True)
class KeptOut:
    """What one document changed: `document` is what may come into force of it.

    `gone`: clients that lost a key by it. `refused`: clients for which it names a key that was
    taken out before. `held`: clients it no longer suspends, with a serial that is not higher.
    """

    document: ClientsDocument
    known: KnownKeys
    gone: tuple[ClientId, ...]
    refused: tuple[ClientId, ...]
    held: tuple[ClientId, ...]


@dataclass(frozen=True, slots=True)
class KnownKeys:
    """What the documents in force so far said. Immutable: `admit` answers with the next one."""

    in_force: Mapping[KeyHash, ClientId] = field(default=MappingProxyType({}))
    taken_out: Mapping[KeyHash, TakenOut] = field(default=MappingProxyType({}))
    suspended: Mapping[ClientId, int] = field(default=MappingProxyType({}))
    """The highest serial that suspended the client. A file that leaves the client out keeps it,
    and so does a file that has one of its keys under another name."""

    def admit(self, document: ClientsDocument, now: datetime) -> KeptOut:
        """`document` without what was taken away before it, and what it takes away itself.

        A hash that moved to another client is not taken out: its client was renamed. A client that
        was suspended is held under every name it goes by.
        """
        serial = document.serial
        listed = {key.sha256 for entry in document.entries for key in entry.keys}
        lost = {k: c for k, c in self.in_force.items() if k not in listed | self.taken_out.keys()}
        taken_out = {**self.taken_out, **{k: TakenOut(c, now, serial) for k, c in lost.items()}}
        suspends: dict[ClientId, int] = {}
        lifted: set[ClientId] = set()
        entries: list[ClientEntry] = []
        refused: list[ClientId] = []
        held: list[ClientId] = []
        for entry in document.entries:
            client, kept = entry.client, tuple(k for k in entry.keys if k.sha256 not in taken_out)
            if len(kept) < len(entry.keys):
                refused.append(client.client_id)
            names = self._names_of(entry)
            since = max((at for whose, at in self.suspended.items() if whose in names), default=-1)
            if client.suspended:
                suspends[client.client_id] = max(since, serial)
            elif serial <= since:
                held.append(client.client_id)
                suspends[client.client_id] = since
                client = replace(client, suspended=True)
            else:
                lifted |= names
            entries.append(ClientEntry(client, kept))
        suspended = {k: at for k, at in self.suspended.items() if k not in lifted} | suspends
        admitted = replace(document, entries=tuple(entries))
        in_force = {k.sha256: e.client.client_id for e in admitted.entries for k in e.keys}
        known = KnownKeys(in_force, taken_out, suspended)
        gone = tuple(dict.fromkeys(lost.values()))
        return KeptOut(admitted, known, gone, tuple(refused), tuple(held))

    def _names_of(self, entry: ClientEntry) -> set[ClientId]:
        """What this client is called, and what its keys were called until now.

        A file from before a rename has the phone under a name that nobody ever suspended.
        """
        before = (self.in_force.get(key.sha256) for key in entry.keys)
        return {entry.client.client_id, *(whose for whose in before if whose is not None)}

    def given_back(self, clients: frozenset[ClientId]) -> KnownKeys:
        """These keys, with every one that was taken out of `clients` forgotten."""
        kept = {k: gone for k, gone in self.taken_out.items() if gone.client_id not in clients}
        return replace(self, taken_out=kept)

    def beside(self, seen: KnownKeys) -> KnownKeys:
        """These keys and `seen`, which could not be written down: what EITHER says is known."""
        serials = {**self.suspended, **seen.suspended}
        return KnownKeys(
            {**self.in_force, **seen.in_force},
            {**self.taken_out, **seen.taken_out},
            {whose: max(at, self.suspended.get(whose, at)) for whose, at in serials.items()},
        )


class KeyMemoryError(HasoError):
    """The memory of client keys cannot be read or written. The message holds nothing of it."""

    def __init__(self, path: Path, cause: Exception) -> None:
        super().__init__(f"{path.name} could not be read or written ({type(cause).__name__})")
        self.error_type = type(cause).__name__


class KeyMemory:
    """`KnownKeys` over restarts, in one file; with no path, for the life of the process.

    Its directory must exist; the file need not yet. File work runs in ONE thread of its own, and
    the server and the command take turns through `flock` on a lock file beside it. A disk that
    fails, or does not answer, never stops a file that takes a key away: what this process saw
    counts, `failed` says why it was not written, and the next load tries again. A file that cannot
    be READ is never written over: an owner looks at it, and deletes it. POSIX only.
    """

    def __init__(self, clock: Clock, path: Path | None = None) -> None:
        self._clock = clock
        self._path = path
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="key-memory")
        self._seen = KnownKeys()
        self._unwritten = False
        self.failed: tuple[StoreOperation, str] | None = None
        """What the last `admit` could not do with the file, and the error's class name."""

    async def admit(self, document: ClientsDocument) -> KeptOut:
        """Hold `document` to what is remembered, and remember it in turn. Never raises."""
        now, self.failed = self._clock.now(), None
        if self._path is None:
            result = self._seen.admit(document, now)
        else:
            seen = self._seen if self._unwritten else KnownKeys()
            settle = partial(_settle, self._path, seen, document, now)
            loop = asyncio.get_running_loop()
            try:
                work = loop.run_in_executor(self._worker, settle)
                result, self.failed = await wait_at_most(self._clock, work, MEMORY_TIMEOUT_S)
            except TimeoutError as error:
                result, self.failed = None, (StoreOperation.LOAD, type(error).__name__)
            # The file was not read: what this process saw is what there is to go by.
            result = result or self._seen.admit(document, now)
        self._seen, self._unwritten = result.known, self.failed is not None
        return result


def _settle(
    path: Path, seen: KnownKeys, document: ClientsDocument, now: datetime
) -> tuple[KeptOut | None, tuple[StoreOperation, str] | None]:
    """Read, admit and write under one lock. `seen` is what an earlier call could not write."""
    result = None
    try:
        with _locked(path):
            there = read_known_keys(path) or KnownKeys()
            result = there.beside(seen).admit(document, now)
            if result.known != there:
                _write(path, result.known)
    except (OSError, KeyMemoryError) as error:
        operation = StoreOperation.LOAD if result is None else StoreOperation.PUT
        kind = error.error_type if isinstance(error, KeyMemoryError) else type(error).__name__
        return result, (operation, kind)
    return result, None


def read_known_keys(path: Path) -> KnownKeys | None:
    """What the file at `path` remembers; None when there is no file yet. It BLOCKS on the disk.

    Raises:
        KeyMemoryError: The file cannot be read, or is not a memory of client keys.
    """
    try:
        with path.open("rb") as file:
            data = file.read(_LONGEST_FILE + 1)
        if len(data) > _LONGEST_FILE:
            raise InvalidValueError("longer than any memory of client keys can be")
        return _from_wire(json.loads(data))
    except FileNotFoundError:
        return None
    except _DAMAGED as error:
        cause = error
    raise KeyMemoryError(path, cause)  # out here, unchained: a JSON error quotes the file


def give_back(path: Path, clients: frozenset[ClientId]) -> int:
    """Forget that keys of `clients` were taken out; how many. A server takes it in at a reload.

    It BLOCKS on the disk, and waits for the server's own writes: for a command only.

    Raises:
        KeyMemoryError: The file cannot be read or written, or is not a memory of client keys.
            Nothing was changed.
    """
    try:
        with _locked(path):
            before = read_known_keys(path) or KnownKeys()
            after = before.given_back(clients)
            if after != before:
                _write(path, after)
            return len(before.taken_out) - len(after.taken_out)
    except OSError as error:
        cause = error
    raise KeyMemoryError(path, cause)


@contextmanager
def _locked(path: Path) -> Generator[None]:
    lock = path.with_name(f".{path.name}.lock")
    descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, _OWNER_ONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)  # which also gives the lock up


def _write(path: Path, known: KnownKeys) -> None:
    """Write the whole file, durably, in place of the old one: never half of it."""
    temporary = path.with_name(f".{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _OWNER_ONLY)
    with os.fdopen(descriptor, "w", encoding="ascii") as file:
        json.dump(_to_wire(known), file, indent=1)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)  # the rename itself, which a power cut could otherwise undo
    finally:
        os.close(directory)


def _to_wire(known: KnownKeys) -> dict[str, object]:
    return {
        "format": _FORMAT,
        "in_force": dict(known.in_force),
        "taken_out": {
            key: {"client_id": gone.client_id, "at": gone.at.isoformat(), "serial": gone.serial}
            for key, gone in known.taken_out.items()
        },
        "suspended": dict(known.suspended),
    }


def _from_wire(raw: object) -> KnownKeys:
    """Take the file apart. Whatever it holds that is not ours raises one of `_DAMAGED`."""
    if cast("dict[str, object]", raw)["format"] != _FORMAT:
        raise InvalidValueError("a format this version does not know")
    wire = cast("dict[str, dict[str, object]]", raw)
    taken_out = {
        KeyHash(key): TakenOut(
            _client_id(cast("dict[str, object]", gone)["client_id"]),
            datetime.fromisoformat(str(cast("dict[str, object]", gone)["at"])),
            _serial(cast("dict[str, object]", gone)["serial"]),
        )
        for key, gone in wire["taken_out"].items()
    }
    return KnownKeys(
        {KeyHash(key): _client_id(whose) for key, whose in wire["in_force"].items()},
        taken_out,
        {ClientId(whose): _serial(serial) for whose, serial in wire["suspended"].items()},
    )


def _client_id(written: object) -> ClientId:
    if not isinstance(written, str):
        raise InvalidValueError("a client id is text")
    return ClientId(written)


def _serial(written: object) -> int:
    if type(written) is not int:
        raise InvalidValueError("a serial is a whole number")
    return written

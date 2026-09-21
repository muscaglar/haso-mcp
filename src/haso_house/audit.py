"""The durable audit trail: append-only JSON lines in a file that rotates at a size budget.

`JsonlAuditLog` is the production `AuditSink` (`haso_house.ports.stores`). Use cases write their
DECISION record BEFORE they act and refuse to act when that fails, so a record is on the disk
when `record` returns, and this server alone can never fill that disk: a file the next line
would take past its budget is rotated (`audit.jsonl` becomes `audit.1.jsonl`, that one
`audit.2.jsonl`, and so on) and a fixed number of old files is kept. A line is one whole record
in the wire form of `AuditRecord`, never rewritten and never split across two files.

`JsonlAuditLog` is the async face that reports telemetry, `_WorkerThread` takes blocking work
off the event loop, and `_AuditFiles` is that work. POSIX only: the files are guarded by `flock`.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import stat
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import fields
from functools import partial
from itertools import chain, islice
from pathlib import Path
from typing import BinaryIO, cast

from haso_house.clock import SystemClock
from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.clients import ClientKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import HasoError
from haso_house.domain.json_types import JsonValue
from haso_house.ports.clock import Clock
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName

_BLOCK_BYTES = 64 * 1024
_LONGEST_LINE = 1024 * 1024
"""No record comes near this. A longer stretch without a line break is damage, and is skipped."""
_OWNER_ONLY = 0o600
"""Lines hold entity ids and what a person said; other users of the machine must not read them."""
_NO_DISK_OR_NO_THREAD = (OSError, RuntimeError)
"""What the disk raises, and what the thread pool raises when it cannot take the work."""

_RECORD_FIELDS = frozenset(spec.name for spec in fields(AuditRecord))
"""The ONLY keys a line may hold, whatever type of record a caller hands over."""
_UTTERANCE_FIELDS = frozenset({"text", "text_digest"})
_KINDS_WITHOUT_UTTERANCE = frozenset({AuditKind.ANNOUNCEMENT, AuditKind.AUTH, AuditKind.CONFIG})
_TOOLS_WITHOUT_UTTERANCE = frozenset(
    {EntryPoint.HOOK_ANNOUNCE, EntryPoint.OUTBOX_ACK, EntryPoint.RESOURCE_OUTBOX}
)


class AuditReadError(HasoError):
    """The audit files could not be read at all. An unreadable LINE is skipped, not an error."""


class JsonlAuditLog:
    """An `AuditSink` over one JSON-lines file and its rotated predecessors.

    Build ONE log per path. The files are locked all the same, so a second log or a second
    process on the same path takes turns with this one instead of rotating its files away.

    Args:
        path: The current file, for example `<data_dir>/audit.jsonl`. Its directory must exist.
        telemetry: Where write failures, record counts and write durations are reported.
        max_bytes: The size budget of one file. A line that would pass it starts a new file.
        keep_files: How many rotated files are kept; anything older is deleted.
        clock: What a write is timed with: the composition root's, or else the host's clock.

    Raises:
        ValueError: `max_bytes` is below 1 or `keep_files` is negative.
    """

    def __init__(
        self,
        path: Path,
        telemetry: Telemetry,
        *,
        max_bytes: int = 50 * 1024 * 1024,
        keep_files: int = 5,
        clock: Clock | None = None,
    ) -> None:
        self._files = _AuditFiles(path, max_bytes=max_bytes, keep_files=keep_files)
        self._name = path.name
        self._telemetry = telemetry
        self._clock = SystemClock() if clock is None else clock
        self._writer = _WorkerThread()
        self._reader = _WorkerThread()

    async def record(self, record: AuditRecord) -> None:
        """Append one record and return once it is on the disk.

        A caller cancelled while it waits its turn has written nothing. One cancelled while its
        line is being written stops waiting, and the worker thread still finishes the line.

        Raises:
            AuditWriteError: The line could not be written, or the file could not be rotated.
        """
        line = _encode(record)
        started = self._clock.monotonic()
        try:
            await self._writer.run(partial(self._files.append, line))
        except _NO_DISK_OR_NO_THREAD as error:
            reason = type(error).__name__
            self._telemetry.observe(MetricName.AUDIT_WRITE_DURATION, self._waited_since(started))
            self._telemetry.event(LogEvent.AUDIT_WRITE_FAILED, kind=record.kind, error_type=reason)
            self._telemetry.count(MetricName.AUDIT_WRITE_FAILURES)
            raise AuditWriteError(f"{self._name} could not be written: {reason}") from error
        self._telemetry.observe(MetricName.AUDIT_WRITE_DURATION, self._waited_since(started))
        self._telemetry.count(MetricName.AUDIT_RECORDS, kind=record.kind)

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        """Return the newest `limit` records, oldest of them first, skipping unreadable lines.

        When the current file holds fewer than `limit`, reading continues into the rotated
        files, the most recent one first. Writers are not held up while the answer is put
        together. A log nobody has written to is empty.

        Raises:
            AuditReadError: A file exists but could not be read.
        """
        if limit <= 0:
            return ()
        try:
            return await self._reader.run(partial(self._files.newest, limit))
        except _NO_DISK_OR_NO_THREAD as error:
            reason = type(error).__name__
            raise AuditReadError(f"{self._name} could not be read: {reason}") from error

    def _waited_since(self, started: float) -> float:
        return self._clock.monotonic() - started


class _WorkerThread:
    """Runs blocking work in a worker thread, ONE piece at a time; the rest wait on the loop.

    `asyncio.to_thread` alone parks one thread of the loop's shared pool for every call made
    while the disk hangs, until the key reload and the outbox have none left. Here a turn is
    waited for without a thread, and a caller cancelled meanwhile leaves without having started.
    One cancelled while its work RUNS cannot stop the thread: the turn passes on when IT is done.
    """

    def __init__(self) -> None:
        self._turn = asyncio.Lock()

    async def run[ResultT](self, work: Callable[[], ResultT]) -> ResultT:
        """Wait for the turn, then return what `work` returns, or raise what it raises."""
        await self._turn.acquire()
        try:
            job = asyncio.get_running_loop().run_in_executor(None, work)
        except BaseException:
            self._turn.release()  # no thread took the work, so nothing will ever pass the turn on
            raise
        job.add_done_callback(self._pass_the_turn_on)
        return await asyncio.shield(job)

    def _pass_the_turn_on[ResultT](self, job: asyncio.Future[ResultT]) -> None:
        self._turn.release()
        job.exception()  # looked at here: a failure whose caller has left is not "never retrieved"


class _AuditFiles:
    """The current file and its rotated predecessors. Every method BLOCKS on the disk.

    Appending, rotating and opening the files for a read exclude each other through `flock` on a
    lock file beside the log: between the writing and the reading thread, between two logs on
    one path, and between processes.
    """

    def __init__(self, path: Path, *, max_bytes: int, keep_files: int) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        if keep_files < 0:
            raise ValueError("keep_files cannot be negative")
        self._path = path
        self._lock_path = path.with_name(f".{path.name}.lock")
        self._max_bytes = max_bytes
        self._keep_files = keep_files
        self._rotated_name = re.compile(
            rf"{re.escape(path.stem)}\.([1-9][0-9]*){re.escape(path.suffix)}"
        )

    def append(self, line: bytes) -> None:
        """Write one whole line to the end of the current file, rotating first when it is full."""
        with self._locked():
            if self._is_full(len(line)):
                self._rotate()
            self._path.touch(mode=_OWNER_ONLY)  # only a NEW file gets the mode
            with self._path.open("ab+") as file:
                if _ends_mid_line(file):
                    file.write(b"\n")  # or this record would be glued to the fragment, and lost
                file.write(line)
                file.flush()
                os.fsync(file.fileno())

    def newest(self, limit: int) -> tuple[AuditRecord, ...]:
        """Return the newest `limit` readable records, oldest of them first."""
        with ExitStack() as opened:
            files = self._opened_newest_first(opened)
            lines = chain.from_iterable(_lines_from_the_end(file) for file in files)
            records = (record for line in lines if (record := _decode(line)) is not None)
            return tuple(reversed(list(islice(records, limit))))

    def _opened_newest_first(self, opened: ExitStack) -> list[BinaryIO]:
        """Open every file that exists: the only part of a read that needs the lock.

        A rotation that follows renames and deletes files; it cannot disturb one that is open.
        """
        files: list[BinaryIO] = []
        with suppress(FileNotFoundError), self._locked():  # no directory yet: nothing to read
            rotated = self._rotated()
            for path in (self._path, *(rotated[number] for number in sorted(rotated))):
                with suppress(FileNotFoundError):
                    files.append(opened.enter_context(path.open("rb")))
        return files

    @contextmanager
    def _locked(self) -> Generator[None]:
        descriptor = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, _OWNER_ONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)  # which also gives the lock up

    def _is_full(self, incoming: int) -> bool:
        try:
            status = self._path.stat()
        except FileNotFoundError:
            return False
        # An EMPTY file is never rotated: a line larger than the budget gets a file of its own
        # instead of rotating for ever. Something that is not a file fails when it is opened.
        holds_lines = stat.S_ISREG(status.st_mode) and status.st_size > 0
        return holds_lines and status.st_size + incoming > self._max_bytes

    def _rotate(self) -> None:
        # From the oldest to the newest, so that a rename never lands on a file still needed.
        files = {0: self._path, **self._rotated()}
        for number in sorted(files, reverse=True):
            if number >= self._keep_files:
                files[number].unlink()
            else:
                later = f"{self._path.stem}.{number + 1}{self._path.suffix}"
                files[number].replace(self._path.with_name(later))

    def _rotated(self) -> dict[int, Path]:
        """The rotated files that exist, by number: 1 is the most recent."""
        siblings = list(self._path.parent.iterdir())
        matches = ((self._rotated_name.fullmatch(sibling.name), sibling) for sibling in siblings)
        return {int(match.group(1)): sibling for match, sibling in matches if match}


def _encode(record: AuditRecord) -> bytes:
    """One record as one line.

    Only the fields `AuditRecord` itself declares are written, so nothing a caller attaches to a
    record (a key, a hash, a token, state attributes) can reach the disk. Free text is kept only
    where it can be what a person SAID to the house: on an announcement, a refused key or a
    reload, on anything an automation did, and on the entry points that carry an announcement or
    a node's answer to one, it is dropped, with its digest (a templated sentence can be guessed).
    ASCII-only JSON keeps a line break or a lone surrogate from splitting a line or failing.
    """
    no_utterance = (
        record.kind in _KINDS_WITHOUT_UTTERANCE
        or record.client_kind is ClientKind.AUTOMATION
        or record.tool in _TOOLS_WITHOUT_UTTERANCE
    )
    allowed = _RECORD_FIELDS - _UTTERANCE_FIELDS if no_utterance else _RECORD_FIELDS
    wire = {name: value for name, value in record.to_wire().items() if name in allowed}
    return json.dumps(wire, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"


def _decode(line: bytes) -> AuditRecord | None:
    """Read one line back; None when it is not a record (torn, damaged or blank)."""
    with suppress(ValueError, RecursionError):  # bad JSON, and `InvalidValueError` for bad fields
        wire = json.loads(line)
        if isinstance(wire, dict):
            return AuditRecord.from_wire(cast("Mapping[str, JsonValue]", wire))
    return None


def _ends_mid_line(file: BinaryIO) -> bool:
    """Whether a write was cut short (a full disk, a crash), leaving a line without its end."""
    if file.seek(0, os.SEEK_END) == 0:
        return False
    file.seek(-1, os.SEEK_END)
    return file.read(1) != b"\n"


def _lines_from_the_end(file: BinaryIO) -> Generator[bytes]:
    """Yield the lines of an open file, last line first, reading a block at a time from its end.

    `tail` wants a few dozen records from a file of many megabytes, so the file is never read
    as a whole, and every byte is handled once however long a line turns out to be.
    """
    pieces: list[bytes] = []  # the line being put together, its LAST piece first
    position = file.seek(0, os.SEEK_END)
    while position > 0:
        step = min(_BLOCK_BYTES, position)
        position -= step
        file.seek(position)
        first, *rest = file.read(step).split(b"\n")
        if rest:
            # The last piece BEGINS the line whose later pieces are held; `first` ends another.
            yield _joined([*pieces, rest.pop()])
            yield from reversed(rest)
            pieces = []
        if _fits(pieces):  # a line that no longer does is damage: given up, not collected
            pieces.append(first)
    yield _joined(pieces)


def _joined(pieces: list[bytes]) -> bytes:
    """The line the pieces make, or nothing when it is longer than any record can be."""
    return b"".join(reversed(pieces)) if _fits(pieces) else b""


def _fits(pieces: list[bytes]) -> bool:
    return sum(map(len, pieces)) <= _LONGEST_LINE

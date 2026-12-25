"""The durable audit trail: append-only JSON lines in a file that rotates at a size budget.

`JsonlAuditLog` is the async face, `_WorkerThread` takes blocking work off the event loop, and
`_AuditFiles` is that work. `read_audit_since` is the offline read of a command that serves nothing,
and `NoAuditLog` the sink of one that only evaluates. `forget_words` is the ONE thing that changes a
line once it is written. POSIX only: the files are guarded by `flock`.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import stat
from collections.abc import Callable, Container, Generator, Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, fields
from datetime import datetime
from functools import partial
from itertools import chain, islice
from pathlib import Path
from typing import BinaryIO, cast

from haso_house.audit_words import UTTERANCE_FIELDS, SaidBy, as_line
from haso_house.domain import AuditKind, AuditRecord, EntryPoint, JsonValue
from haso_house.ports import AuditReadError, AuditWriteError, Clock, LogEvent, MetricName, Telemetry

AUDIT_FILE = "audit.jsonl"
"""The log's name in the server's data directory: written by `serve`, read by `insights`."""

_MAX_BYTES = 50 * 1024 * 1024
_KEEP_FILES = 5
_BLOCK_BYTES = 64 * 1024
_LONGEST_LINE = 1024 * 1024
"""No record comes near this. A longer stretch without a line break is damage, and is skipped."""
_OWNER_ONLY = 0o600
"""Lines hold entity ids and what a person said; other users of the machine must not read them."""
_NO_DISK_OR_NO_THREAD = (OSError, RuntimeError)
"""What the disk raises, and what the thread pool raises when it cannot take the work."""

_RECORD_FIELDS = frozenset(spec.name for spec in fields(AuditRecord))
"""The ONLY keys a line may hold, whatever type of record a caller hands over."""
_KINDS_WITHOUT_UTTERANCE = frozenset({AuditKind.ANNOUNCEMENT, AuditKind.AUTH, AuditKind.CONFIG})
_TOOLS_WITHOUT_UTTERANCE = frozenset({EntryPoint.OUTBOX_ACK, EntryPoint.RESOURCE_OUTBOX})


class JsonlAuditLog:
    """An `AuditSink` over one JSON-lines file and its rotated predecessors.

    The directory of `path` must exist. `max_bytes` is the budget of one file; `keep_files` is how
    many rotated files are kept.

    Raises:
        ValueError: `max_bytes` is below 1 or `keep_files` is negative.
    """

    def __init__(
        self,
        path: Path,
        telemetry: Telemetry,
        *,
        clock: Clock,
        max_bytes: int = _MAX_BYTES,
        keep_files: int = _KEEP_FILES,
    ) -> None:
        self._files = _AuditFiles(path, max_bytes=max_bytes, keep_files=keep_files)
        self._name = path.name
        self._telemetry = telemetry
        self._clock = clock
        self._writer = _WorkerThread()
        self._reader = _WorkerThread()

    async def record(self, record: AuditRecord) -> None:
        """Append one record and return once it is on the disk.

        Cancelled while waiting its turn, nothing is written; cancelled mid-write, the worker
        thread still finishes the line.

        Raises:
            AuditWriteError: The line could not be written, or the file could not be rotated.
        """
        line = _encode(record)
        started = self._clock.monotonic()
        try:
            lost = await self._writer.run(partial(self._files.append, line))
        except _NO_DISK_OR_NO_THREAD as error:
            reason = type(error).__name__
            self._telemetry.observe(MetricName.AUDIT_WRITE_DURATION, self._waited_since(started))
            self._telemetry.event(LogEvent.AUDIT_WRITE_FAILED, kind=record.kind, error_type=reason)
            self._telemetry.count(MetricName.AUDIT_WRITE_FAILURES)
            raise AuditWriteError(f"{self._name} could not be written: {reason}") from error
        if record.kind is not AuditKind.CHALLENGE:  # `/metrics` answers anyone: see its catalogue
            self._telemetry.observe(MetricName.AUDIT_WRITE_DURATION, self._waited_since(started))
            self._telemetry.count(MetricName.AUDIT_RECORDS, kind=record.kind)
        if lost is not None:
            # Days, where months are expected, means that something is writing the history out.
            age_s = round(max(0.0, self._clock.now().timestamp() - lost))
            self._telemetry.event(LogEvent.AUDIT_HISTORY_DROPPED, age_s=age_s)

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        """Return the newest `limit` records, oldest of them first, skipping unreadable lines.

        Reading continues into the rotated files when the current one holds fewer.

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


class NoAuditLog:
    """The `AuditSink` of a command that only evaluates (`lint`, `reach`, `policy-explain`).

    Such a command runs the server's own code beside the running server. What it does is not
    something the house did, so none of it may stand in the server's trail: it keeps nothing.
    """

    async def record(self, record: AuditRecord) -> None:
        """Keep nothing."""

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        """Nothing was kept."""
        return ()


@dataclass(frozen=True, slots=True)
class AuditStretch:
    """A stretch of the trail, oldest record first.

    `unreadable` is how many lines of the files read are no record this build knows: torn by a
    power cut, damaged, or a newer build's. Nobody can say when they were written.
    """

    records: tuple[AuditRecord, ...]
    unreadable: int = 0


def read_audit_since(path: Path, since: datetime) -> AuditStretch:
    """Return the records written from `since` on, oldest first, rotated files included.

    It BLOCKS on the disk: for an offline command, never for the server. Records are not in time
    order (a clock set after a boot, a coalesced refusal written late), so a file is read whole;
    reading goes back from the newest file and ends at the first that holds only older records.

    Raises:
        AuditReadError: A file exists but could not be read.
    """
    try:
        return _AuditFiles(path).since(since)
    except OSError as error:
        reason = type(error).__name__
        raise AuditReadError(f"{path.name} could not be read: {reason}") from error


def forget_words(
    path: Path, *, before: datetime | None = None, clients: Container[str] = frozenset()
) -> int:
    """Take what people said out of the log, rotated files included; from how many records.

    A copy of it put aside beside it under a date (`audit.20261201.jsonl`) loses the words too.

    `text` and `text_digest` go, for whoever guesses a short sentence can check it against the
    digest, from every record written before `before` and every record of `clients`, whenever it
    was written. Who did what, and when, stays. It BLOCKS on the disk, though never an append for
    longer than the last few lines take. A second pass waits for the first.

    Raises:
        AuditWriteError: A file could not be read or rewritten. Each is replaced whole or not at
            all, so the next pass goes on from there.
    """
    try:
        return _AuditFiles(path).forget(SaidBy(clients, before))
    except OSError as error:
        reason = type(error).__name__
        raise AuditWriteError(f"{path.name} could not be rewritten: {reason}") from error


class _WorkerThread:
    """Runs blocking work in a worker thread, ONE piece at a time; the rest wait on the loop.

    Waiting without a thread keeps a hung disk from using up the loop's shared thread pool.
    Cancelling a caller whose work RUNS cannot stop the thread: the turn passes on when it is done.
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
        await asyncio.wait([job])  # no `shield`: from 3.14 it reports a failure whose caller left
        return job.result()

    def _pass_the_turn_on[ResultT](self, job: asyncio.Future[ResultT]) -> None:
        self._turn.release()
        job.exception()  # looked at here: a failure whose caller has left is not "never retrieved"


class _AuditFiles:
    """The current file and its rotated predecessors. Every method BLOCKS on the disk.

    Appending, rotating and opening for a read exclude each other through `flock` on a lock file
    beside the log, across threads and processes.
    """

    def __init__(
        self, path: Path, *, max_bytes: int = _MAX_BYTES, keep_files: int = _KEEP_FILES
    ) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        if keep_files < 0:
            raise ValueError("keep_files cannot be negative")
        self._path = path
        self._lock_path = path.with_name(f".{path.name}.lock")
        self._max_bytes = max_bytes
        self._keep_files = keep_files
        # Three digits hold every number `audit_keep_files` allows. A longer one is a date, and the
        # file a copy the owner put aside: rotating would delete it, as older than the oldest kept.
        self._rotated_name = re.compile(
            rf"{re.escape(path.stem)}\.([1-9][0-9]{{0,2}}){re.escape(path.suffix)}"
        )
        self._any_number = re.compile(rf"{re.escape(path.stem)}\.[0-9]+{re.escape(path.suffix)}")

    def append(self, line: bytes) -> float | None:
        """Write one whole line to the end of the current file, rotating first when it is full.

        Returns when the newest record that rotating DELETED was written, as a timestamp.
        """
        with self._locked():
            lost = self._rotate() if self._is_full(len(line)) else None
            self._path.touch(mode=_OWNER_ONLY)  # only a NEW file gets the mode
            with self._path.open("ab+") as file:
                if _ends_mid_line(file):
                    file.write(b"\n")  # or this record would be glued to the fragment, and lost
                file.write(line)
                file.flush()
                os.fsync(file.fileno())
        return lost

    def newest(self, limit: int) -> tuple[AuditRecord, ...]:
        """Return the newest `limit` readable records, oldest of them first."""
        with ExitStack() as opened:
            return tuple(reversed(list(islice(self._newest_first(opened), limit))))

    def since(self, at: datetime) -> AuditStretch:
        """Return the readable records from `at` on, and how many lines could not be read."""
        kept: list[AuditRecord] = []
        unreadable = 0
        with ExitStack() as opened:
            for file in self._opened_newest_first(opened):
                records: list[AuditRecord] = []
                for line in _lines_from_the_end(file):
                    if (record := _decode(line)) is not None:
                        records.append(record)
                    elif line.strip():
                        unreadable += 1
                recent = [record for record in records if record.at >= at]
                if records and not recent:
                    break  # a whole file of older records: the files before it are older still
                kept.extend(recent)
        return AuditStretch(tuple(reversed(kept)), unreadable)

    def _newest_first(self, opened: ExitStack) -> Iterator[AuditRecord]:
        files = self._opened_newest_first(opened)
        return chain.from_iterable(_records_from_the_end(file) for file in files)

    def _opened_newest_first(self, opened: ExitStack) -> list[BinaryIO]:
        """Open every file that exists: the only part of a read that needs the lock.

        A rotation that follows renames and deletes files; it cannot disturb one that is open.
        """
        files: list[BinaryIO] = []
        # No directory yet: nothing to read.
        with suppress(FileNotFoundError), self._locked(create=False):
            rotated = self._rotated()
            for path in (self._path, *(rotated[number] for number in sorted(rotated))):
                with suppress(FileNotFoundError):
                    files.append(opened.enter_context(path.open("rb")))
        return files

    @contextmanager
    def _locked(self, *, create: bool = True) -> Generator[None]:
        """Hold the lock. A READER creates none: run as root, it would lock the server out.

        Where there is no lock file no server has written, so a reader has nobody to wait for.
        """
        if not create and not self._lock_path.exists():
            yield
            return
        descriptor = os.open(
            self._lock_path, os.O_RDWR | (os.O_CREAT if create else 0), _OWNER_ONLY
        )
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

    def _rotate(self) -> float | None:
        # From the oldest to the newest, so that a rename never lands on a file still needed.
        files = {0: self._path, **self._rotated()}
        lost: float | None = None
        for number in sorted(files, reverse=True):
            if number >= self._keep_files:
                lost = files[number].stat().st_mtime  # the last is the newest of those deleted
                files[number].unlink()
            else:
                later = f"{self._path.stem}.{number + 1}{self._path.suffix}"
                files[number].replace(self._path.with_name(later))
        return lost

    def _rotated(self) -> dict[int, Path]:
        """The rotated files that exist, by number: 1 is the most recent."""
        siblings = list(self._path.parent.iterdir())
        matches = ((self._rotated_name.fullmatch(sibling.name), sibling) for sibling in siblings)
        return {int(match.group(1)): sibling for match, sibling in matches if match}

    def _put_aside(self) -> list[Path]:
        """Copies whose number is a date: never read as the log, but they hold what it held."""
        rotated = self._rotated().values()
        siblings = (path for path in self._path.parent.iterdir() if path not in rotated)
        return sorted(p for p in siblings if self._any_number.fullmatch(p.name) and p.is_file())

    def forget(self, said: SaidBy) -> int:
        """Take the words out of every record that `said` names; from how many.

        A record that stands in the log and in a copy put aside is counted once.
        """
        copy = self._path.with_name(f".{self._path.name}.words.tmp")
        directory = os.open(self._path.parent, os.O_RDONLY)
        try:
            # One pass at a time: a second would put back what the first took out of the same file.
            fcntl.flock(directory, fcntl.LOCK_EX)
            with ExitStack() as opened:
                files = self._opened_newest_first(opened)
                changed = sum(self._rewrite(file, copy, said) for file in files)
                # After the log: one that is not the server's to read must not keep the words there.
                for path in self._put_aside():
                    aside = opened.enter_context(path.open("rb"))
                    changed = max(changed, self._rewrite(aside, copy, said))
            os.fsync(directory)
            return changed
        finally:
            copy.unlink(missing_ok=True)  # words of a pass that failed, now or before a restart
            os.close(directory)

    def _rewrite(self, file: BinaryIO, copy: Path, said: SaidBy) -> int:
        """Put a copy without those words in the file's place; from how many records they went.

        The copy is made while others append, and only what they appended meanwhile is copied under
        the lock: an action waits for its audit record, and is refused when that takes too long.
        """
        if all(said.taken_out_of(line) is line for line in file):
            return 0  # not even written: a memory card wears out
        file.seek(0)
        descriptor = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _OWNER_ONLY)
        with os.fdopen(descriptor, "wb") as new:
            changed = _copy_on(file, new, said, torn=False)
            with self._locked():
                was = os.fstat(file.fileno())
                candidates = (self._path, *self._rotated().values(), *self._put_aside())
                there = [p for p in candidates if p.exists() and os.path.samestat(p.stat(), was)]
                if there:  # else a rotation has deleted it, words and all
                    changed += _copy_on(file, new, said, torn=True)
                    os.fchmod(new.fileno(), stat.S_IMODE(was.st_mode))
                    os.utime(copy, ns=(was.st_atime_ns, was.st_mtime_ns))  # what rotating reads
                    copy.replace(there[0])
        return changed


def _encode(record: AuditRecord) -> bytes:
    """One record as one line, holding only the fields `AuditRecord` itself declares.

    Free text and its digest are kept only where they can be what a person SAID to the house.
    ASCII-only JSON keeps a line break or a lone surrogate from splitting a line or failing.
    """
    no_utterance = (
        record.kind in _KINDS_WITHOUT_UTTERANCE or record.tool in _TOOLS_WITHOUT_UTTERANCE
    )
    allowed = _RECORD_FIELDS - UTTERANCE_FIELDS if no_utterance else _RECORD_FIELDS
    wire = {name: value for name, value in record.to_wire().items() if name in allowed}
    return as_line(wire)


def _decode(line: bytes) -> AuditRecord | None:
    """Read one line back; None when it is not a record (torn, damaged or blank)."""
    with suppress(ValueError, RecursionError):  # bad JSON, and `InvalidValueError` for bad fields
        wire = json.loads(line)
        if isinstance(wire, dict):
            return AuditRecord.from_wire(cast("Mapping[str, JsonValue]", wire))
    return None


def _copy_on(file: BinaryIO, into: BinaryIO, said: SaidBy, *, torn: bool) -> int:
    """Copy the lines from where `file` stands to its end, durably; how many lost their words.

    Without `torn` it stops before a line with no end, which is being written or was cut short.
    """
    changed = 0
    for line in file:
        if not torn and not line.endswith(b"\n"):
            file.seek(-len(line), os.SEEK_CUR)
            break
        kept = said.taken_out_of(line)
        changed += kept is not line
        into.write(kept)
    into.flush()
    os.fsync(into.fileno())
    return changed


def _ends_mid_line(file: BinaryIO) -> bool:
    """Whether a write was cut short (a full disk, a crash), leaving a line without its end."""
    if file.seek(0, os.SEEK_END) == 0:
        return False
    file.seek(-1, os.SEEK_END)
    return file.read(1) != b"\n"


def _records_from_the_end(file: BinaryIO) -> Iterator[AuditRecord]:
    """The readable records of an open file, last one first."""
    lines = _lines_from_the_end(file)
    return (record for line in lines if (record := _decode(line)) is not None)


def _lines_from_the_end(file: BinaryIO) -> Generator[bytes]:
    """Yield the lines of an open file, last line first, reading a block at a time from its end."""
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

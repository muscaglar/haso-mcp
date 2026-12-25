"""Who may call the server: the clients.yaml file source, the key registry, keygen.

Only HASHES of keys exist here. No error, log line or `repr` repeats a value from the file, which
may be a hash, or a key pasted into the wrong field.
"""

from __future__ import annotations

import asyncio
import hmac
import math
import pathlib
import secrets
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import yaml

from haso_house.domain import (
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    Client,
    ClientEntry,
    ClientId,
    ClientsDocument,
    KeyCheck,
    KeyCredential,
    KeyHash,
    KeyStatus,
    key_hash,
)
from haso_house.keys.document import parse_clients
from haso_house.keys.memory import KeptOut, KeyMemory
from haso_house.ports import (
    Clock,
    KeySource,
    KeySourceError,
    LogEvent,
    MetricName,
    Telemetry,
    wait_at_most,
)

KEY_ENTROPY_BYTES = 32
SOURCE_TIMEOUT_S = 10.0  # the longest the registry waits for its source
EXPIRY_WARNING_DAYS = 14.0
WARNING_REPEAT_S = 86_400.0  # between loads, an expiry warning is repeated once a day
READS_AT_MOST = 3  # of a source that changes under the read, before the load is given up
FAILURE_REPEAT_S = 3_600.0  # a poll that keeps failing in the same way says so once an hour


class _NoRepeatsLoader(yaml.SafeLoader):
    """The safe YAML loader, but a key written twice (or merged, then overridden) is an error."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):  # PyYAML would let the last `suspended:` win, silently
            raise yaml.MarkedYAMLError(problem="a repeated key", problem_mark=node.start_mark)
        return mapping


class YamlKeySource:
    """The `KeySource` over a clients.yaml on disk. Both methods raise `KeySourceError`, naming it.

    File work runs in ONE thread of the source's own, so a hung file system cannot use up the
    event loop's shared thread pool.
    """

    def __init__(self, path: pathlib.Path) -> None:
        self._path = path
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clients-file")

    async def load(self) -> ClientsDocument:
        """Read and validate the file."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._worker, self._guarded, self._read)

    async def fingerprint(self) -> str:
        """Return modification time, size and inode: any edit or replacement changes one of them."""
        loop = asyncio.get_running_loop()
        status = await loop.run_in_executor(self._worker, self._guarded, self._path.stat)
        return f"{status.st_mtime_ns}-{status.st_size}-{status.st_ino}"

    def _read(self) -> ClientsDocument:
        with self._path.open("rb") as stream:
            raw = yaml.load(stream, Loader=_NoRepeatsLoader)  # noqa: S506  a SafeLoader
        return parse_clients(raw)

    def _guarded[ResultT](self, work: Callable[[], ResultT]) -> ResultT:
        try:
            return work()
        except KeySourceError as error:  # the parser's complaint: a path and a client, no value
            reason = str(error)
        except OSError as error:
            missing = isinstance(error, FileNotFoundError)
            reason = "does not exist" if missing else f"cannot be read ({type(error).__name__})"
        except yaml.YAMLError as error:
            # Never the parser's own text: it quotes the offending line, which may hold a hash.
            mark = getattr(error, "problem_mark", None)
            where = f" (near line {mark.line + 1})" if mark else ""
            reason = f"not valid YAML, or a key written twice{where}"
        except (ValueError, RecursionError):  # not quoted either: int() repeats what it was given
            reason = "holds a value YAML cannot build (an impossible date, an endless number)"
        raise KeySourceError(f"{self._path}: {reason}")  # raised out here: no chained content


class _ExpiryReport:
    """Says how long the clients can still authenticate: one gauge, a warning per client.

    A client's figure is in days, to its LONGEST-lived key, and infinite when nothing can expire.
    A suspended client has none: its keys open nothing, and would hold the gauge down for ever.
    The gauge is the SOONEST of them, so `/metrics`, which needs no key, names no client; the
    warning in the log says which client it is.
    """

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        self._clock = clock
        self._telemetry = telemetry
        self._warned_at = -math.inf

    def publish(self, document: ClientsDocument, *, loaded: bool) -> None:
        """Set the gauge; warn after a load and otherwise once every `WARNING_REPEAT_S`."""
        now, tick = self._clock.now(), self._clock.monotonic()
        warn = loaded or tick - self._warned_at >= WARNING_REPEAT_S
        self._warned_at = tick if warn else self._warned_at
        served = (entry for entry in document.entries if not entry.client.suspended)
        days = {entry.client.client_id: _days_left(entry, now) for entry in served}
        soonest = min(days.values(), default=math.inf)
        self._telemetry.gauge(MetricName.KEY_DAYS_UNTIL_EXPIRY, soonest)
        for client_id, left in days.items():
            if warn and left <= EXPIRY_WARNING_DAYS:
                self._telemetry.event(LogEvent.KEYS_EXPIRING, key_owner=client_id, days_left=left)


def _days_left(entry: ClientEntry, now: datetime) -> float:
    """Days until the client's longest-lived key expires; infinite when nothing of it can."""
    ends = [key.not_after for key in entry.keys if key.not_after is not None]
    if not ends or len(ends) < len(entry.keys):
        return math.inf
    return round((max(ends) - now).total_seconds() / 86_400, 2)


class KeyRegistry:
    """The `ClientDirectory`: who the clients are, by the document in force (at first, nobody).

    It runs no task of its own: the composition root calls `reload` and `reload_if_changed`.
    A failed load never takes a working document away. `key_alone_ceiling` is the policy's
    key-alone entity cap: a document in which a client states a HIGHER one fails its load.
    `memory` keeps out what an earlier document took away; the default remembers no restart.
    """

    def __init__(
        self,
        source: KeySource,
        clock: Clock,
        telemetry: Telemetry,
        *,
        key_alone_ceiling: int = DEFAULT_KEY_ALONE_MAX_ENTITIES,
        memory: KeyMemory | None = None,
    ) -> None:
        self._source = source
        self._memory = memory or KeyMemory(clock)
        self._ceiling = key_alone_ceiling
        self._clock = clock
        self._telemetry = telemetry
        self._expiry = _ExpiryReport(clock, telemetry)
        self._loading = asyncio.Lock()
        self._fingerprint: str | None = None
        self._last_failure: tuple[str, str | None] | None = None
        self._failure_said = -math.inf
        self._document = ClientsDocument(0, ())
        self.changed: frozenset[ClientId] = frozenset()
        """The clients the last load added, removed or changed, a key of theirs included."""
        self._install(self._document)

    def __repr__(self) -> str:
        return f"KeyRegistry(serial={self.serial}, clients={len(self._clients)})"

    @property
    def serial(self) -> int:
        """The serial of the clients document in force; 0 before the first load."""
        return self._document.serial

    def authenticate(self, presented_key: str) -> KeyCheck:
        """Check a presented key against EVERY stored hash in constant time. Never raises.

        The loop has no early exit, so its duration says nothing about which hash matched.
        """
        try:
            presented = key_hash(presented_key)
        except UnicodeError:  # a lone surrogate cannot be encoded, so it cannot be anyone's key
            return KeyCheck(KeyStatus.UNKNOWN)
        match: tuple[KeyCredential, Client] | None = None
        for stored in self._credentials:
            if hmac.compare_digest(presented, stored[0].sha256):
                match = stored
        if match is None:
            return KeyCheck(KeyStatus.UNKNOWN)
        live = match[0].is_valid_at(self._clock.now())
        return KeyCheck(KeyStatus.VALID if live else KeyStatus.EXPIRED, match[1])

    def get(self, client_id: ClientId) -> Client | None:
        """Return the client with this id as the CURRENT document has it, or None."""
        return self._clients.get(client_id)

    def still_opens(self, client_id: ClientId, key: KeyHash) -> bool:
        """Whether the key with this stored hash is this client's now: listed, and not expired."""
        now = self._clock.now()
        return any(
            stored.sha256 == key and client.client_id == client_id and stored.is_valid_at(now)
            for stored, client in self._credentials
        )

    def everyone(self) -> tuple[Client, ...]:
        """Return every client, in document order."""
        return tuple(self._clients.values())

    async def reload(self) -> None:
        """Load the document and put it in force, changed or not: for start-up and SIGHUP.

        Raises:
            KeySourceError: The load failed or timed out; the previous document stays in force.
        """
        outcome = await self._refresh(polled=False)
        if isinstance(outcome, KeySourceError):
            raise outcome  # raised out here, so that nothing of the source's own error is chained

    async def reload_if_changed(self) -> bool:
        """Reload when the source's fingerprint changed; return whether a new document is in force.

        A file that was written again as it was (every deployment copies it) is no new document,
        unless it would give back what stays out: that is said at every load.

        Never raises: a failure is logged (a lasting one every `FAILURE_REPEAT_S`) and retried
        at the next poll.
        """
        installed = await self._refresh(polled=True) is True
        if not installed:  # the one call made on a timer also keeps the expiry gauges current
            self._expiry.publish(self._document, loaded=False)
        return installed

    async def _refresh(self, *, polled: bool) -> bool | KeySourceError:
        async with self._loading:
            fingerprint = None
            try:
                fingerprint = await self._ask(self._source.fingerprint())
                if polled and fingerprint == self._fingerprint:
                    return False
                fingerprint, document = await self._read(fingerprint)
                _refuse_raised_caps(document, self._ceiling)
            except Exception as error:  # whatever a source raises, the poll must outlive it
                return self._failed(error, fingerprint, polled=polled)
            admitted = await self._memory.admit(document)
            document = admitted.document
            calm = self._fingerprint is not None and self._last_failure is None
            self._fingerprint, self._last_failure = fingerprint, None
            # What stays out makes an older copy equal to the document in force; that is told all
            # the same (`keys.kept_out`), and so is a memory that could not be read or written.
            silent = not (admitted.refused or admitted.held or self._memory.failed)
            if polled and calm and silent and document == self._document:
                return False  # the file was written again as it was: nothing to put on record
            self._install(document)
            clients = [entry.client for entry in document.entries]
            wide = sum(c.key_alone.all_areas or c.witness_scope.all_areas for c in clients)
            counts = {"clients": len(clients), "all_area_clients": wide}
            self._telemetry.event(LogEvent.KEYS_LOADED, serial=document.serial, **counts)
            self._report(admitted)
            self._expiry.publish(document, loaded=True)
            return True

    async def _read(self, before: str) -> tuple[str, ClientsDocument]:
        """The document, read whole, with the fingerprint it had BEFORE and still had after.

        A file caught in the middle of a save can be valid: without its last lines a suspended
        client is not suspended, and the clients after them are gone.
        """
        for _ in range(READS_AT_MOST):
            document = await self._ask(self._source.load())
            after = await self._ask(self._source.fingerprint())
            if after == before:
                return before, document
            before = after
        raise KeySourceError("it went on changing while it was read")

    def _report(self, admitted: KeptOut) -> None:
        """Say which clients lost a key by this load, and what it could not give back."""
        for event, clients in (
            (LogEvent.KEYS_TAKEN_OUT, admitted.gone),
            (LogEvent.KEYS_KEPT_OUT, admitted.refused),
            (LogEvent.KEYS_KEPT_SUSPENDED, admitted.held),
        ):
            for client_id in clients:
                self._telemetry.event(event, key_owner=client_id, serial=admitted.document.serial)
        if self._memory.failed is not None:
            operation, kind = self._memory.failed
            event = LogEvent.KEYS_MEMORY_FAILED
            self._telemetry.event(event, operation=operation, error_type=kind)

    def _failed(self, error: Exception, fingerprint: str | None, *, polled: bool) -> KeySourceError:
        """Log a failed load, a lasting one not at every poll, and word it as the port's error."""
        failure, tick = (type(error).__name__, fingerprint), self._clock.monotonic()
        lasting = polled and failure == self._last_failure
        if not lasting or tick - self._failure_said >= FAILURE_REPEAT_S:
            self._telemetry.event(LogEvent.KEYS_LOAD_FAILED, error_type=failure[0])
            self._failure_said = tick
        self._last_failure = failure
        cause = error if isinstance(error, KeySourceError) else failure[0]  # no stranger's text
        return KeySourceError(f"the clients document was not loaded: {cause}")

    def _ask[ResultT](self, work: Awaitable[ResultT]) -> Awaitable[ResultT]:
        return wait_at_most(self._clock, work, SOURCE_TIMEOUT_S)

    def _install(self, document: ClientsDocument) -> None:
        before, now = (
            {entry.client.client_id: entry for entry in held.entries}
            for held in (self._document, document)
        )
        self.changed = frozenset(i for i in before | now if before.get(i) != now.get(i))
        self._document = document
        self._clients = {entry.client.client_id: entry.client for entry in document.entries}
        self._credentials = [(key, e.client) for e in document.entries for key in e.keys]


def _refuse_raised_caps(document: ClientsDocument, ceiling: int) -> None:
    """A client's own key-alone cap only ever LOWERS the policy's. Names a place, never an id."""
    for at, entry in enumerate(document.entries):
        own = entry.client.key_alone.max_entities
        if own is not None and own > ceiling:
            raise KeySourceError(
                f"clients[{at}].key_alone.max_entities: must not be above key_alone_max_entities "
                f"of policy.yaml ({ceiling}): a client can only lower it"
            )


def generate_key() -> tuple[str, KeyHash]:
    """Mint a new API key (32 bytes from the system's CSPRNG, URL-safe) and its stored hash."""
    key = secrets.token_urlsafe(KEY_ENTROPY_BYTES)
    return key, key_hash(key)

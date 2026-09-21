"""Who may call the server: the clients.yaml parser, its file source, the key registry, keygen.

Only HASHES of keys exist here. No error, log line or `repr` repeats a value from the file, which
may be a hash, or a key pasted into the wrong field: complaints name a path and a client id.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hmac
import math
import pathlib
import re
import secrets
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from pydantic_core import PydanticCustomError

from haso_house.domain import (
    MAX_KEYS_PER_CLIENT,
    SCOPE_DOMAINS,
    AreaId,
    Client,
    ClientEntry,
    ClientId,
    ClientKind,
    ClientLimits,
    ClientsDocument,
    EntityRef,
    InvalidValueError,
    KeyAloneScope,
    KeyCheck,
    KeyCredential,
    KeyHash,
    KeyStatus,
    LabelId,
    Scope,
    WitnessScope,
    key_hash,
)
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
FAILURE_REPEAT_S = 3_600.0  # a poll that keeps failing in the same way says so once an hour

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
_CLIENT_ID = re.compile(r"\S{1,64}")  # also a log token and a metric label, hence short, no spaces
_KEY_MATERIAL = re.compile(r"[A-Za-z0-9_-]{43}")  # a generated key is 43 such characters, a hash 64
_DOMAIN = re.compile(r"[a-z0-9_]+")  # as Home Assistant writes a domain
_ALL = "all"  # the one word `areas` takes in place of a list
_WORDING = {  # our words for the validator's commonest complaints; its own wording otherwise
    "missing": "is required",
    "extra_forbidden": "is not a known key",
    "unexpected_keyword_argument": "is not a known key",
    "model_type": "must be a mapping",
    "dataclass_type": "must be a mapping",
    "too_long": f"holds more than {MAX_KEYS_PER_CLIENT} keys (two are a rotation overlap)",
}


def _instant(written: object) -> datetime:
    """Read a `not_after`: ISO 8601 text or a YAML timestamp with a UTC offset, and nothing else."""
    try:
        moment = datetime.fromisoformat(written.strip()) if isinstance(written, str) else written
    except ValueError:  # not passed on: its message repeats the text
        moment = None
    if isinstance(moment, datetime) and moment.utcoffset() is not None:
        return moment.astimezone(UTC)
    raise PydanticCustomError("not_an_instant", "must be a timestamp with a UTC offset")


def _names(written: object) -> list[str] | None:
    """The trimmed texts of a YAML list (or `!!set`); None when it is not one of non-blank texts."""
    if not isinstance(written, list | set):
        return None
    items = list(cast("Iterable[object]", written))
    names = [item.strip() for item in items if isinstance(item, str)]
    return names if len(names) == len(items) and all(names) else None


def _areas(written: object) -> frozenset[AreaId] | Literal["all"]:
    """Read `areas`: a list of area ids, or the word `all` for every area the house has."""
    if written == _ALL:
        return _ALL
    names = _names(written)
    if names is None:
        raise PydanticCustomError("not_areas", "must be a list of area ids, or the word all")
    return frozenset(AreaId(name) for name in names)


def _domains(written: object) -> frozenset[str]:
    """Read `domains`. Only an ABSENT key means any domain: a blank or empty one grants nothing."""
    names = _names(written)
    if not names:
        raise PydanticCustomError("no_domains", "must list at least one domain (absent: any)")
    if not all(_DOMAIN.fullmatch(name) for name in names):
        raise PydanticCustomError("not_a_domain", "holds a name that is not a-z, 0-9 and _ only")
    if not SCOPE_DOMAINS.issuperset(names):  # a lock, a switch, a script: the owner would be misled
        told = "holds a domain no scope can grant (routines are never scoped): would grant nothing"
        raise PydanticCustomError("idle_domain", told)
    return frozenset(names)


class _Shape(BaseModel):
    """What a mapping of clients.yaml may hold: no unknown key, text trimmed and never blank."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)


class _KeyShape(_Shape):
    """One entry of `keys`: a stored hash and, if the key is to retire, the instant it does."""

    sha256: str = Field(strict=True, pattern=r"^[0-9a-f]{64}$")
    # Absent means no expiry; a line left blank, or a number, is a slip and refused, not guessed at.
    not_after: Annotated[datetime | None, BeforeValidator(_instant)] = None


class _WhereShape(_Shape):
    """What both scopes say of WHERE they reach: listed areas or `all`, narrowed by `domains`."""

    areas: Annotated[frozenset[AreaId] | Literal["all"], BeforeValidator(_areas)] = frozenset()
    domains: Annotated[frozenset[str] | None, BeforeValidator(_domains)] = None

    @property
    def listed(self) -> frozenset[AreaId]:
        """The areas written out one by one; none when the word `all` stands for them."""
        return frozenset() if isinstance(self.areas, str) else self.areas


class _KeyAloneShape(_WhereShape):
    """`key_alone`: where, and the entities pinned one by one."""

    shared: frozenset[EntityRef] = frozenset()

    def scope(self) -> KeyAloneScope:
        return KeyAloneScope(self.listed, self.shared, self.areas == _ALL, self.domains)


class _WitnessShape(_WhereShape):
    """`witness_scope`: where, and the labels that grant their entities one by one."""

    labels: frozenset[LabelId] = frozenset()

    def scope(self) -> WitnessScope:
        return WitnessScope(self.listed, self.labels, self.areas == _ALL, self.domains)


class _ClientShape(_Shape):
    """One entry of `clients`, under the names docs/CONTRACTS.md section 7 gives its keys."""

    client_id: str = Field(alias="id", strict=True, pattern=f"^{_CLIENT_ID.pattern}$")
    kind: ClientKind
    scopes: frozenset[Scope] = frozenset()
    area: AreaId | None = None
    keys: Annotated[tuple[_KeyShape, ...], Field(max_length=MAX_KEYS_PER_CLIENT)] = ()
    key_alone: _KeyAloneShape = _KeyAloneShape()
    witness_scope: _WitnessShape = _WitnessShape()
    witness: EntityRef | None = None
    anchor: EntityRef | None = None
    limits: ClientLimits = ClientLimits()
    suspended: Annotated[bool, Field(strict=True)] = False  # "no" is a mistake, not a false

    def entry(self) -> ClientEntry:
        """Build the domain's entry, which applies the domain's own rules (scopes, witness pin)."""
        if min(dataclasses.astuple(self.limits)) < 0:
            raise InvalidValueError("a rate limit cannot be negative")
        client = Client(
            client_id=ClientId(self.client_id),
            kind=self.kind,
            scopes=self.scopes,
            area=self.area,
            key_alone=self.key_alone.scope(),
            witness_scope=self.witness_scope.scope(),
            witness_pin=self.witness,
            anchor=self.anchor,
            limits=self.limits,
            suspended=self.suspended,
        )
        keys = tuple(KeyCredential(KeyHash(key.sha256), key.not_after) for key in self.keys)
        return ClientEntry(client, keys)


class _FileShape(_Shape):
    """The whole document: a serial that grows with every edit, and the clients."""

    serial: Annotated[int, Field(strict=True, ge=0)]
    clients: tuple[_ClientShape, ...] = ()


def parse_clients(raw: Mapping[str, object]) -> ClientsDocument:
    """Validate the content of a clients.yaml (docs/CONTRACTS.md section 7), all or nothing.

    Raises:
        KeySourceError: The document is invalid; the message names the path, never a value.
    """
    shape = _shaped(raw)
    entries: list[ClientEntry] = []
    for at, client in enumerate(shape.clients):
        try:
            entries.append(client.entry())
        except InvalidValueError as error:  # the domain's messages hold no value from the file
            raise KeySourceError(f"{_place(raw, ('clients', at))}: {error}") from None
    _refuse_repeats(raw, entries)  # with a path; the document's own check cannot say where
    return ClientsDocument(shape.serial, tuple(entries))


def _shaped(raw: object) -> _FileShape:
    """Check names and types. Only the first complaint is kept, and never the rejected input."""
    try:
        return _FileShape.model_validate(raw)
    except ValidationError as error:
        first = error.errors(include_url=False, include_context=False, include_input=False)[0]
    # Raised out here, so that the validator's error, which holds the input, is not chained.
    problem = _WORDING.get(first["type"], first["msg"])
    raise KeySourceError(f"{_place(raw, first['loc'])}: {problem}")


def _place(raw: object, loc: Sequence[int | str]) -> str:
    """Name a place in the document: its path and, if its id may be shown, the client around it."""
    path, client = "", ""
    for part in loc:
        name = part if isinstance(part, str) and _PLAIN_NAME.fullmatch(part) else "(not shown)"
        path += f"[{part}]" if isinstance(part, int) else f"{'.' if path else ''}{name}"
    if len(loc) > 1 and loc[0] == "clients":
        with contextlib.suppress(LookupError, TypeError):  # the input may have any shape at all
            client_id = cast("Any", raw)["clients"][loc[1]]["id"]
            if isinstance(client_id, str) and _may_be_shown(client_id.strip(), raw):
                client = f" (client {client_id.strip()!r})"
    return f"{path or 'the document'}{client}"


def _may_be_shown(client_id: str, raw: object) -> bool:
    """Whether a client id may go into a message: never when it is, or could be, a key or a hash.

    People paste things into the wrong field. The file is searched as text: its shape cannot matter.
    """
    if not _CLIENT_ID.fullmatch(client_id) or _KEY_MATERIAL.search(client_id):
        return False
    try:
        own_hash = key_hash(client_id)
    except UnicodeError:  # what cannot be encoded cannot be logged either
        return False
    text = repr(raw)
    return own_hash not in text.lower() and f"'sha256': {client_id!r}" not in text


def _refuse_repeats(raw: object, entries: Sequence[ClientEntry]) -> None:
    """Refuse an id that is a key or a hash of the file, then whatever is used twice, naming both.

    A shared hash would let one key act as two principals, a shared pin one press confirm for two.
    """
    hashes = {key.sha256 for entry in entries for key in entry.keys}
    for at, entry in enumerate(entries):
        if entry.client.client_id in hashes or key_hash(entry.client.client_id) in hashes:
            raise KeySourceError(f"clients[{at}].id: must not be a key or a key hash of this file")
    seen: dict[object, tuple[int | str, ...]] = {}
    for at, entry in enumerate(entries):
        claims: dict[tuple[int | str, ...], object] = {("id",): ("id", entry.client.client_id)}
        if entry.client.witness_pin is not None:
            claims[("witness",)] = entry.client.witness_pin
        claims |= {("keys", index, "sha256"): key.sha256 for index, key in enumerate(entry.keys)}
        for tail, claim in claims.items():
            here = ("clients", at, *tail)
            first = seen.setdefault(claim, here)
            if first != here:
                raise KeySourceError(f"{_place(raw, here)}: already used at {_place(raw, first)}")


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
            reason = f"cannot be read ({type(error).__name__})"
        except yaml.YAMLError as error:
            # Never the parser's own text: it quotes the offending line, which may hold a hash.
            mark = getattr(error, "problem_mark", None)
            where = f" (near line {mark.line + 1})" if mark else ""
            reason = f"not valid YAML, or a key written twice{where}"
        except (ValueError, RecursionError):  # not quoted either: int() repeats what it was given
            reason = "holds a value YAML cannot build (an impossible date, an endless number)"
        raise KeySourceError(f"{self._path}: {reason}")  # raised out here: no chained content


class _ExpiryReport:
    """Says how long each client can still authenticate: a gauge each, a warning near the end.

    The figure is in days, to the client's LONGEST-lived key; infinite when nothing can expire
    and, so that no stale figure keeps an alert firing, for a client that left the document.
    """

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        self._clock = clock
        self._telemetry = telemetry
        self._published: set[ClientId] = set()
        self._warned_at = -math.inf

    def publish(self, document: ClientsDocument, *, loaded: bool) -> None:
        """Set every gauge; warn after a load and otherwise once every `WARNING_REPEAT_S`."""
        now, tick = self._clock.now(), self._clock.monotonic()
        warn = loaded or tick - self._warned_at >= WARNING_REPEAT_S
        self._warned_at = tick if warn else self._warned_at
        days = dict.fromkeys(self._published, math.inf)
        days.update({entry.client.client_id: _days_left(entry, now) for entry in document.entries})
        for client_id, left in days.items():
            self._telemetry.gauge(MetricName.KEY_DAYS_UNTIL_EXPIRY, left, client_id=client_id)
            if warn and left <= EXPIRY_WARNING_DAYS:
                self._telemetry.event(LogEvent.KEYS_EXPIRING, key_owner=client_id, days_left=left)
        self._published = {entry.client.client_id for entry in document.entries}


def _days_left(entry: ClientEntry, now: datetime) -> float:
    """Days until the client's longest-lived key expires; infinite when nothing of it can."""
    ends = [key.not_after for key in entry.keys if key.not_after is not None]
    if not ends or len(ends) < len(entry.keys):
        return math.inf
    return round((max(ends) - now).total_seconds() / 86_400, 2)


class KeyRegistry:
    """The `ClientDirectory`: who the clients are, by the document in force (at first, nobody).

    It runs no task of its own: the composition root calls `reload` and `reload_if_changed`.
    A failed load never takes a working document away.
    """

    def __init__(self, source: KeySource, clock: Clock, telemetry: Telemetry) -> None:
        self._source = source
        self._clock = clock
        self._telemetry = telemetry
        self._expiry = _ExpiryReport(clock, telemetry)
        self._loading = asyncio.Lock()
        self._fingerprint: str | None = None
        self._last_failure: tuple[str, str | None] | None = None
        self._failure_said = -math.inf
        self._install(ClientsDocument(0, ()))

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
                # Taken BEFORE the read, so that an edit landing during the read differs next time.
                fingerprint = await self._ask(self._source.fingerprint())
                if polled and fingerprint == self._fingerprint:
                    return False
                document = await self._ask(self._source.load())
            except Exception as error:  # whatever a source raises, the poll must outlive it
                return self._failed(error, fingerprint, polled=polled)
            self._install(document)
            self._fingerprint, self._last_failure = fingerprint, None
            clients = [entry.client for entry in document.entries]
            wide = sum(c.key_alone.all_areas or c.witness_scope.all_areas for c in clients)
            counts = {"clients": len(clients), "all_area_clients": wide}
            self._telemetry.event(LogEvent.KEYS_LOADED, serial=document.serial, **counts)
            self._expiry.publish(document, loaded=True)
            return True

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
        self._document = document
        self._clients = {entry.client.client_id: entry.client for entry in document.entries}
        self._credentials = [(key, e.client) for e in document.entries for key in e.keys]


def generate_key() -> tuple[str, KeyHash]:
    """Mint a new API key (32 bytes from the system's CSPRNG, URL-safe) and its stored hash."""
    key = secrets.token_urlsafe(KEY_ENTROPY_BYTES)
    return key, key_hash(key)

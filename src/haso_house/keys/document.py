"""The clients.yaml parser: from what the owner wrote to a validated `ClientsDocument`.

Only HASHES of keys exist here. No error repeats a value from the file, which may be a hash, or a
key pasted into the wrong field: complaints name a path and a client id.
"""

from __future__ import annotations

import contextlib
import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from pydantic_core import PydanticCustomError

from haso_house.domain import (
    HARD_KEY_ALONE_MAX_ENTITIES,
    MAX_KEYS_PER_CLIENT,
    SCOPE_DOMAINS,
    AnnounceSource,
    AreaId,
    Client,
    ClientConfirm,
    ClientEntry,
    ClientId,
    ClientKind,
    ClientLimits,
    ClientsDocument,
    EntityRef,
    InvalidValueError,
    KeyAloneScope,
    KeyCredential,
    KeyHash,
    LabelId,
    OutboxPriority,
    RoutineId,
    Scope,
    WitnessScope,
    key_hash,
)
from haso_house.ports import (
    KeySourceError,
)

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
_LIMITS = frozenset(limit.name for limit in dataclasses.fields(ClientLimits))
_CLIENT_ID = re.compile(r"\S{1,64}")  # also a log token and a metric label, hence short, no spaces
_KEY_MATERIAL = re.compile(r"[A-Za-z0-9_-]{43}")  # a generated key is 43 such characters, a hash 64
_DOMAIN = re.compile(r"[a-z0-9_]+")  # as Home Assistant writes a domain
_ALL = "all"  # the one word `areas` takes in place of a list
_NONE = "none"  # the one word `routines` takes in place of a list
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


def _cap(written: object) -> int:
    """Read `max_entities`. Only an ABSENT key means the policy's cap: a blank line is a slip."""
    if type(written) is not int or not 1 <= written <= HARD_KEY_ALONE_MAX_ENTITIES:
        bound = {"most": HARD_KEY_ALONE_MAX_ENTITIES}  # the bound is said; what was written, never
        raise PydanticCustomError("not_a_cap", "must be a whole number from 1 to {most}", bound)
    return written


def _confirm(written: object) -> ClientConfirm:
    """Read `confirm`. Only an ABSENT key leaves it to policy: no word here switches asking off."""
    if isinstance(written, str) and written in ClientConfirm:
        return ClientConfirm(written)
    told = "must be the word routines or the word always (absent: policy.yaml alone decides)"
    raise PydanticCustomError("not_a_confirm", told)


def _routines(written: object) -> frozenset[RoutineId]:
    """Read `routines`: a list of routine ids, or the word `none`. Only an ABSENT key means every.

    A blank line or an empty list is refused: one owner means "none" by it and another "any".
    """
    if written == _NONE:
        return frozenset()
    names = _names(written)
    if not names:
        told = "must be a list of routine ids of policy.yaml, or the word none (absent: every one)"
        raise PydanticCustomError("not_routines", told)
    return frozenset(RoutineId(name) for name in names)


def _kind(written: object) -> object:
    """Say what replaced the one kind that is gone, where the validator would only list the rest."""
    if written == "automation":
        told = "automation is gone with the announce hook: list the text helper under announce_from"
        raise PydanticCustomError("kind_removed", told)
    return written


class _Shape(BaseModel):
    """What a mapping of clients.yaml may hold: no unknown key, text trimmed and never blank."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)


class _KeyShape(_Shape):
    """One entry of `keys`: a stored hash and, if the key is to retire, the instant it does."""

    sha256: str = Field(strict=True, pattern=r"^[0-9a-f]{64}$")
    # Absent means no expiry; a line left blank, or a number, is a slip and refused, not guessed at.
    not_after: Annotated[datetime | None, BeforeValidator(_instant)] = None


def _pin(written: object) -> object:
    """Refuse a `witness` with nothing after it: only an ABSENT key means there is no button."""
    if written is None:
        told = "has nothing after it: write its value, or leave the key out"
        raise PydanticCustomError("bare_key", told)
    return written


def _limits(written: object) -> object:
    """Refuse what pydantic would make a count of in a dataclass: `yes` is not one a minute."""
    given = written
    limits = cast("dict[object, object]", given) if isinstance(given, dict) else {}
    for name, count in limits.items():
        if name in _LIMITS and type(count) is not int:
            raise PydanticCustomError(
                "not_a_limit", "{name} must be a whole number", {"name": name}
            )
    return written


class _WhereShape(_Shape):
    """What both scopes say of WHERE they reach: listed areas or `all`, narrowed by `domains`."""

    areas: Annotated[frozenset[AreaId] | Literal["all"], BeforeValidator(_areas)] = frozenset()
    domains: Annotated[frozenset[str] | None, BeforeValidator(_domains)] = None

    @property
    def listed(self) -> frozenset[AreaId]:
        """The areas written out one by one; none when the word `all` stands for them."""
        return frozenset() if isinstance(self.areas, str) else self.areas


class _KeyAloneShape(_WhereShape):
    """`key_alone`: where, the entities pinned one by one, and how many one call may touch."""

    shared: frozenset[EntityRef] = frozenset()
    max_entities: Annotated[int | None, BeforeValidator(_cap)] = None

    def scope(self) -> KeyAloneScope:
        everywhere = self.areas == _ALL
        return KeyAloneScope(self.listed, self.shared, everywhere, self.domains, self.max_entities)


class _WitnessShape(_WhereShape):
    """`witness_scope`: where, and the labels that grant their entities one by one."""

    labels: frozenset[LabelId] = frozenset()

    def scope(self) -> WitnessScope:
        return WitnessScope(self.listed, self.labels, self.areas == _ALL, self.domains)


class _AnnounceShape(_Shape):
    """One entry of `announce_from`: the text helper, and how what it says is rated."""

    entity: EntityRef
    priority: OutboxPriority = OutboxPriority.NORMAL
    tainted: Annotated[bool, Field(strict=True)] = True  # absent means tainted, never clean


class _ClientShape(_Shape):
    """One entry of `clients`, under the names docs/CONTRACTS.md section 7 gives its keys."""

    client_id: str = Field(alias="id", strict=True, pattern=f"^{_CLIENT_ID.pattern}$")
    kind: Annotated[ClientKind, BeforeValidator(_kind)]
    scopes: frozenset[Scope] = frozenset()
    area: AreaId | None = None
    keys: Annotated[tuple[_KeyShape, ...], Field(max_length=MAX_KEYS_PER_CLIENT)] = ()
    key_alone: _KeyAloneShape = _KeyAloneShape()
    witness_scope: _WitnessShape = _WitnessShape()
    witness: Annotated[EntityRef | None, BeforeValidator(_pin)] = None
    anchor: EntityRef | None = None
    announce_from: tuple[_AnnounceShape, ...] = ()
    limits: Annotated[ClientLimits, BeforeValidator(_limits)] = ClientLimits()
    suspended: Annotated[bool, Field(strict=True)] = False  # "no" is a mistake, not a false
    confirm: Annotated[ClientConfirm | None, BeforeValidator(_confirm)] = None
    routines: Annotated[frozenset[RoutineId] | None, BeforeValidator(_routines)] = None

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
            announce_from=tuple(
                AnnounceSource(listed.entity, listed.priority, listed.tainted)
                for listed in self.announce_from
            ),
            limits=self.limits,
            suspended=self.suspended,
            confirm=self.confirm,
            routines=self.routines,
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

"""Who is calling: scopes, clients and their reach, stored keys and the clients document."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.actions import HARD_KEY_ALONE_MAX_ENTITIES
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, ClientId, KeyHash, LabelId, RoutineId
from haso_house.domain.outbox import OutboxPriority

# ------------------------------------------------------------------------------------------------
# Scopes: what a key may ask for at all, before any entity or tier is considered.
# ------------------------------------------------------------------------------------------------


class Scope(StrEnum):
    """A coarse permission attached to an API key; it opens a group of tools, never an entity."""

    HOUSE_ACT = "house:act"
    HOUSE_READ = "house:read"
    NODE_SELF = "node:self"
    OPERATOR_READ = "operator:read"
    OPERATOR_TRANSCRIPTS = "operator:transcripts"
    """Adds to `OPERATOR_READ` the words people said, which audit records hold. Opens no tool."""
    HOUSEHOLD_READ = "household:read"
    HOUSEHOLD_WRITE = "household:write"


# ------------------------------------------------------------------------------------------------
# Clients: who is calling and what their key opens.
# ------------------------------------------------------------------------------------------------

WITNESS_PIN_DOMAIN = "binary_sensor"
"""The only domain a witness pin may have.

No `HouseService` targets it, so a client can never press its own witness through this server.
"""

REFUSED_WITNESS_PLATFORMS = frozenset(
    {"mqtt", "tasmota"}  # state arrives from the broker
    | {"template", "group", "threshold", "trend", "bayesian"}  # follow other entities
    | {"tod", "workday"}  # follow the clock
    | {"command_line", "rest", "ping"}  # polled by software
)
"""Platforms whose binary sensors prove nothing about a finger on a button.

A guard-rail against likely mistakes, not a proof: the owner must still pin a physical button.
"""


class ClientKind(StrEnum):
    """What sort of program holds the key. Bounded, so it is safe as a metric label."""

    VOICE = "voice"
    OPERATOR = "operator"


KIND_SCOPES: Mapping[ClientKind, frozenset[Scope]] = MappingProxyType(
    {
        ClientKind.VOICE: frozenset(
            {
                Scope.HOUSE_ACT,
                Scope.HOUSE_READ,
                Scope.NODE_SELF,
                Scope.HOUSEHOLD_READ,
                Scope.HOUSEHOLD_WRITE,
            }
        ),
        ClientKind.OPERATOR: frozenset({Scope.OPERATOR_READ, Scope.OPERATOR_TRANSCRIPTS}),
    }
)
"""The scopes each kind of client may hold."""


@dataclass(frozen=True, slots=True)
class KeyAloneScope:
    """The entities a client may actuate with no evidence beyond its key.

    `shared` is a small named set outside `areas`, by rename-proof reference. `all_areas` stands
    for every area of the house; `domains`, when given, narrows the areas to those domains.
    `max_entities` LOWERS, for this client, how many entities the key alone may touch in one
    call; None leaves the policy's cap, and the key registry refuses one above it.

    Raises:
        InvalidValueError: `max_entities` outside 1..`HARD_KEY_ALONE_MAX_ENTITIES`.
    """

    areas: frozenset[AreaId] = frozenset()
    shared: frozenset[EntityRef] = frozenset()
    all_areas: bool = False
    domains: frozenset[str] | None = None
    max_entities: int | None = None

    def __post_init__(self) -> None:
        own = self.max_entities
        if own is not None and not 1 <= own <= HARD_KEY_ALONE_MAX_ENTITIES:
            raise InvalidValueError(
                f"key_alone.max_entities must be 1 to {HARD_KEY_ALONE_MAX_ENTITIES}"
            )


@dataclass(frozen=True, slots=True)
class WitnessScope:
    """The wider, still deny-by-default, set of entities a client may actuate with a witness."""

    areas: frozenset[AreaId] = frozenset()
    labels: frozenset[LabelId] = frozenset()
    all_areas: bool = False
    domains: frozenset[str] | None = None


def covers(
    scope: KeyAloneScope | WitnessScope, entity: Entity, house_areas: Container[AreaId]
) -> bool:
    """THE covering rule: whether `scope` puts `entity` within reach. Deny by default.

    A `shared` pin and a label name their entities one by one, so `domains` does not narrow them.
    `all_areas` means the areas the house HAS (`house_areas`): an entity with no area, or with
    one the registry does not know, is never covered by it.
    """
    if isinstance(scope, KeyAloneScope):
        if entity.ref in scope.shared:
            return True
    elif entity.labels & scope.labels:
        return True
    if scope.domains is not None and entity.domain not in scope.domains:
        return False
    if scope.all_areas:
        return entity.area_id is not None and entity.area_id in house_areas
    return entity.area_id in scope.areas


ANNOUNCE_DOMAIN = "input_text"
"""The only domain an `announce_from` helper may have. No `HouseService` targets it: the server
reads what Home Assistant wrote there and can never write it back."""

MAX_ANNOUNCE_SOURCES = 4
"""Most helpers one client may list under `announce_from`."""


@dataclass(frozen=True, slots=True)
class AnnounceSource:
    """One text helper whose new value is spoken by the client that lists it.

    `tainted` defaults to True: whoever can write the helper in Home Assistant decides what the
    node SAYS. The owner clears it only for a helper that fixed-text automations alone write.
    """

    entity: EntityRef
    priority: OutboxPriority = OutboxPriority.NORMAL
    tainted: bool = True


@dataclass(frozen=True, slots=True)
class ClientLimits:
    """Per-client rate limits; a bucket refills continuously up to its per-minute figure.

    `announce_per_minute` bounds what a client's `announce_from` helpers may queue for it.
    `challenge_mints_per_10_min` is an exact sliding window of 600 s over the challenges nobody
    confirmed (a confirmed one gives its place back); retries are free.
    """

    act_per_minute: int = 30
    read_per_minute: int = 60
    self_per_minute: int = 12
    operator_per_minute: int = 60
    announce_per_minute: int = 12
    challenge_mints_per_10_min: int = 6
    household_write_per_minute: int = 6


class ClientConfirm(StrEnum):
    """What a client's `confirm` has asked first, on every request and whatever the turn claims.

    It ADDS a soft confirmation and takes nothing away: a press that is owed is still owed. A
    client answers a soft one itself, so it guards against a request nobody meant, never against
    whoever holds the key.
    """

    ROUTINES = "routines"
    """Every routine it runs."""

    ALWAYS = "always"
    """Everything it has the house do."""


@dataclass(frozen=True, slots=True)
class Client:
    """An authenticated caller. Contains no key material, so it is safe to log and audit.

    Attributes:
        area: The caller's room, ALWAYS from here and never from an argument; None unless a node.
        witness_pin: The entity whose off-to-on edge is this client's witness; None: no WITNESS.
        anchor: Any entity of a device in the client's room; gives area-less sentences an area.
        announce_from: The text helpers whose new value this node speaks (voice only).
        suspended: True refuses every request while keeping the entry.
        confirm: What it has asked first besides what policy asks; None: policy alone decides.
        routines: The ONLY routines of policy.yaml there are for it; None: every one.

    Raises:
        InvalidValueError: A scope the kind may not hold, `operator:transcripts` without
            `operator:read`, a pin that is not a `WITNESS_PIN_DOMAIN` entity or is on a refused
            platform, an `announce_from` on a client that is not voice, with more than
            `MAX_ANNOUNCE_SOURCES` entries, another domain than `ANNOUNCE_DOMAIN`, or a repeat,
            or a `confirm` or `routines` on a client that is not voice.
    """

    client_id: ClientId
    kind: ClientKind
    scopes: frozenset[Scope]
    area: AreaId | None = None
    key_alone: KeyAloneScope = field(default_factory=KeyAloneScope)
    witness_scope: WitnessScope = field(default_factory=WitnessScope)
    witness_pin: EntityRef | None = None
    anchor: EntityRef | None = None
    announce_from: tuple[AnnounceSource, ...] = ()
    limits: ClientLimits = field(default_factory=ClientLimits)
    suspended: bool = False
    confirm: ClientConfirm | None = None
    routines: frozenset[RoutineId] | None = None

    def __post_init__(self) -> None:
        foreign = sorted(scope.value for scope in self.scopes - KIND_SCOPES[self.kind])
        if foreign:
            raise InvalidValueError(f"a client of kind {self.kind.value} cannot hold {foreign}")
        if Scope.OPERATOR_TRANSCRIPTS in self.scopes and Scope.OPERATOR_READ not in self.scopes:
            raise InvalidValueError(
                "operator:transcripts adds to operator:read and opens nothing alone: list both"
            )
        pin = self.witness_pin
        if pin is not None and (
            pin.domain != WITNESS_PIN_DOMAIN or pin.platform in REFUSED_WITNESS_PLATFORMS
        ):
            raise InvalidValueError(
                f"a witness pin is a {WITNESS_PIN_DOMAIN} of a platform a person must touch"
            )
        problem = _announce_problem(self.kind, self.announce_from)
        if problem is not None:
            raise InvalidValueError(problem)
        narrowed = self.confirm is not None or self.routines is not None
        if narrowed and self.kind is not ClientKind.VOICE:
            raise InvalidValueError(
                "only a voice client acts, so only a voice client takes confirm and routines"
            )

    def has_scope(self, scope: Scope) -> bool:
        """Whether the client's key opens `scope`. A suspended client has no scopes."""
        return not self.suspended and scope in self.scopes

    def may_run(self, routine: RoutineId) -> bool:
        """Whether there is such a routine for this client, once policy.yaml declares it.

        One outside its `routines` is answered, everywhere, as a name nobody declared.
        """
        return self.routines is None or routine in self.routines

    def asks_first(self, *, routine: bool) -> bool:
        """Whether its `confirm` has a request asked about first; `routine`: it runs one."""
        if self.confirm is ClientConfirm.ROUTINES:
            return routine
        return self.confirm is ClientConfirm.ALWAYS

    def own_rule(self, *, routine: bool = False) -> ClientConfirm | None:
        """Its `confirm`, for the record of a request that it has asked about first; else None."""
        return self.confirm if self.asks_first(routine=routine) else None


def _announce_problem(kind: ClientKind, sources: Sequence[AnnounceSource]) -> str | None:
    """What is wrong with a client's `announce_from`, or None when nothing is."""
    helpers = [source.entity for source in sources]
    if sources and kind is not ClientKind.VOICE:
        return "only a voice client speaks, so only a voice client takes announce_from"
    if len(sources) > MAX_ANNOUNCE_SOURCES:
        return f"announce_from lists at most {MAX_ANNOUNCE_SOURCES} helpers"
    if any(helper.domain != ANNOUNCE_DOMAIN for helper in helpers):
        return f"an announce_from entity is an {ANNOUNCE_DOMAIN} helper"
    if _has_repeat(helpers):
        return "announce_from lists one helper twice"
    return None


# ------------------------------------------------------------------------------------------------
# Client keys in stored form, the clients document, and the result of checking a key.
# ------------------------------------------------------------------------------------------------

MAX_KEYS_PER_CLIENT = 2
"""Two keys at once is a rotation overlap; more is a mistake."""

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def key_hash(presented_key: str) -> KeyHash:
    """Return the stored form of an API key: the hex SHA-256 of its UTF-8 bytes.

    A plain digest suffices because `keygen` mints keys from 32 random bytes.
    """
    return KeyHash(hashlib.sha256(presented_key.encode("utf-8")).hexdigest())


@dataclass(frozen=True, slots=True)
class KeyCredential:
    """One accepted key of a client, in stored form; the hash is kept out of `repr`.

    `not_after` is the instant (UTC) the key stops working; None means no expiry.

    Raises:
        InvalidValueError: `sha256` is not 64 lower-case hex characters.
    """

    sha256: KeyHash = field(repr=False)
    not_after: datetime | None = None

    def __post_init__(self) -> None:
        if not _SHA256_HEX.fullmatch(self.sha256):
            raise InvalidValueError("a key hash is 64 lower-case hex characters")

    def is_valid_at(self, moment: datetime) -> bool:
        """Whether the key is still inside its lifetime at `moment`."""
        return self.not_after is None or moment < self.not_after


@dataclass(frozen=True, slots=True)
class ClientEntry:
    """A client together with its key hashes: one entry of clients.yaml.

    Raises:
        InvalidValueError: More than `MAX_KEYS_PER_CLIENT` credentials.
    """

    client: Client
    keys: tuple[KeyCredential, ...]

    def __post_init__(self) -> None:
        if len(self.keys) > MAX_KEYS_PER_CLIENT:
            raise InvalidValueError(f"a client holds at most {MAX_KEYS_PER_CLIENT} keys")


@dataclass(frozen=True, slots=True)
class ClientsDocument:
    """The parsed content of clients.yaml; `serial` increases with every edit.

    Raises:
        InvalidValueError: Two entries share a client id, a key hash or a witness pin.
    """

    serial: int
    entries: tuple[ClientEntry, ...]

    def __post_init__(self) -> None:
        ids = [entry.client.client_id for entry in self.entries]
        hashes = [key.sha256 for entry in self.entries for key in entry.keys]
        pins = [e.client.witness_pin for e in self.entries if e.client.witness_pin is not None]
        if _has_repeat(ids) or _has_repeat(hashes) or _has_repeat(pins):
            repeated = sorted(client_id for client_id, n in Counter(ids).items() if n > 1)
            raise InvalidValueError(
                f"client ids, key hashes and witness pins must be unique (repeated ids: {repeated})"
            )


def _has_repeat(values: Sequence[object]) -> bool:
    return len(set(values)) != len(values)


class KeyStatus(StrEnum):
    """What a presented key turned out to be."""

    VALID = "valid"
    """It belongs to a client and is inside its lifetime (the client may still be suspended)."""

    EXPIRED = "expired"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class KeyCheck:
    """The result of checking a presented key. Contains no key material.

    `client` is set for VALID and for EXPIRED (so the refusal can be attributed), not for UNKNOWN.

    Raises:
        InvalidValueError: A client without a known key, or a known key without its client.
    """

    status: KeyStatus
    client: Client | None = None

    def __post_init__(self) -> None:
        if (self.status is KeyStatus.UNKNOWN) != (self.client is None):
            raise InvalidValueError("a key check names a client exactly when the key is known")

    @property
    def principal(self) -> Client | None:
        """The client to serve: the owner of a VALID key, else None."""
        return self.client if self.status is KeyStatus.VALID else None

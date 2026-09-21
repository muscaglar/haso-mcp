"""Who is calling: scopes, clients and their reach, stored keys and the clients document."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.entities import EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, ClientId, KeyHash, LabelId

# ------------------------------------------------------------------------------------------------
# Scopes: what a key may ask for at all, before any entity or tier is considered.
# ------------------------------------------------------------------------------------------------


class Scope(StrEnum):
    """A coarse permission attached to an API key in clients.yaml.

    A scope opens a group of tools; it never opens an entity. Which entities a client may touch is
    decided by the policy engine from the client's area scopes, per request.
    """

    HOUSE_ACT = "house:act"
    """Actuation tools on the voice mount: `handle_utterance`, `act`, `run_routine`."""

    HOUSE_READ = "house:read"
    """Read tools on the voice mount: `find`, `query`, and the context resources."""

    NODE_SELF = "node:self"
    """A node's own housekeeping: `node_hello`, `outbox_ack` and its outbox resource."""

    OPERATOR_READ = "operator:read"
    """Every tool of the read-only operator mount."""

    HOOKS_ANNOUNCE = "hooks:announce"
    """The plain HTTP announce hook, used by automation-kind keys."""


# ------------------------------------------------------------------------------------------------
# Clients: who is calling and what their key opens.
# ------------------------------------------------------------------------------------------------

WITNESS_PIN_DOMAIN = "binary_sensor"
"""The only domain a witness pin may have.

No member of `HouseService` targets it, so a client can never press its own witness through this
server: the self-confirming pin (a light in the client's own room, say) is unrepresentable.
"""

REFUSED_WITNESS_PLATFORMS = frozenset(
    {"mqtt", "tasmota"}  # state arrives from the broker
    | {"template", "group", "threshold", "trend", "bayesian"}  # follow other entities
    | {"tod", "workday"}  # follow the clock
    | {"command_line", "rest", "ping"}  # polled by software
)
"""Platforms whose binary sensors prove nothing about a finger on a button.

An MQTT entity's state can be published by anything with a broker login, including the node being
confirmed; derived sensors follow other entities, which may be ones a key can switch. The list is
a guard-rail against likely mistakes, not a proof: the owner must still pin a physically pressed
button on a locally integrated platform.
"""


class ClientKind(StrEnum):
    """What sort of program holds the key. Bounded, so it is safe as a metric label."""

    VOICE = "voice"
    """A voice node in a room."""

    OPERATOR = "operator"
    """A person's diagnostic tooling; read-only."""

    AUTOMATION = "automation"
    """A Home Assistant automation calling the announce hook."""


KIND_SCOPES: Mapping[ClientKind, frozenset[Scope]] = MappingProxyType(
    {
        ClientKind.VOICE: frozenset({Scope.HOUSE_ACT, Scope.HOUSE_READ, Scope.NODE_SELF}),
        ClientKind.OPERATOR: frozenset({Scope.OPERATOR_READ}),
        ClientKind.AUTOMATION: frozenset({Scope.HOOKS_ANNOUNCE}),
    }
)
"""The scopes each kind of client may hold. An operator entry with `house:act` is a mistake."""


@dataclass(frozen=True, slots=True)
class KeyAloneScope:
    """The entities a client may actuate with no evidence beyond its key.

    Attributes:
        areas: Areas whose entities are in reach; normally just the client's own area.
        shared: A small named set of entities outside those areas, by rename-proof reference.
    """

    areas: frozenset[AreaId] = frozenset()
    shared: frozenset[EntityRef] = frozenset()


@dataclass(frozen=True, slots=True)
class WitnessScope:
    """The wider, still deny-by-default, set of entities a client may actuate with a witness.

    Attributes:
        areas: Areas in reach once a witness confirms.
        labels: Labels whose entities are in reach once a witness confirms.
    """

    areas: frozenset[AreaId] = frozenset()
    labels: frozenset[LabelId] = frozenset()


@dataclass(frozen=True, slots=True)
class ClientLimits:
    """Per-client rate limits. A bucket refills continuously up to its per-minute figure.

    Attributes:
        act_per_minute: Calls to actuating tools.
        read_per_minute: Calls to read tools.
        self_per_minute: Calls to a node's housekeeping tools (hello is a 30 s heartbeat).
        operator_per_minute: Calls to operator tools.
        hooks_per_minute: Calls to the announce hook.
        challenge_mints_per_10_min: New confirmation challenges; retries of a pending one are free.
            Counted in an exact sliding window of 600 s, not a refilling bucket.
    """

    act_per_minute: int = 30
    read_per_minute: int = 60
    self_per_minute: int = 12
    operator_per_minute: int = 60
    hooks_per_minute: int = 12
    challenge_mints_per_10_min: int = 6


@dataclass(frozen=True, slots=True)
class Client:
    """An authenticated caller. Contains no key material, so it is safe to log and audit.

    Attributes:
        client_id: The principal; appears in every audit record.
        kind: What sort of program this is.
        scopes: Tool groups the key opens.
        area: The room the client lives in. The caller's area ALWAYS comes from here, never from a
            tool argument. None for operators and automations.
        key_alone: Reach with the key alone.
        witness_scope: Reach once a witness confirms.
        witness_pin: The one entity whose off-to-on edge counts as this client's witness, or None
            when the client can never satisfy the WITNESS tier. Always a `binary_sensor`, never
            of a platform in `REFUSED_WITNESS_PLATFORMS`, and never shared with another client.
        anchor: Any entity of a device that stands in the client's room. Its device gives Home
            Assistant the area for sentences that name none ("turn on the lights"). Without one,
            such sentences miss the fast path and go to the client's language model instead.
        limits: Rate limits.
        suspended: True refuses every request while keeping the entry (and its audit trail).

    Raises:
        InvalidValueError: A scope the kind may not hold, or a witness pin that could be pressed
            by something other than a person.
    """

    client_id: ClientId
    kind: ClientKind
    scopes: frozenset[Scope]
    area: AreaId | None = None
    key_alone: KeyAloneScope = field(default_factory=KeyAloneScope)
    witness_scope: WitnessScope = field(default_factory=WitnessScope)
    witness_pin: EntityRef | None = None
    anchor: EntityRef | None = None
    limits: ClientLimits = field(default_factory=ClientLimits)
    suspended: bool = False

    def __post_init__(self) -> None:
        foreign = sorted(scope.value for scope in self.scopes - KIND_SCOPES[self.kind])
        if foreign:
            raise InvalidValueError(f"a {self.kind.value} client cannot hold {foreign}")
        pin = self.witness_pin
        if pin is not None and (
            pin.domain != WITNESS_PIN_DOMAIN or pin.platform in REFUSED_WITNESS_PLATFORMS
        ):
            raise InvalidValueError(
                f"a witness pin is a {WITNESS_PIN_DOMAIN} of a platform a person must touch"
            )

    def has_scope(self, scope: Scope) -> bool:
        """Whether the client's key opens `scope`. A suspended client has no scopes."""
        return not self.suspended and scope in self.scopes


# ------------------------------------------------------------------------------------------------
# Client keys in stored form, the clients document, and the result of checking a key.
# ------------------------------------------------------------------------------------------------

MAX_KEYS_PER_CLIENT = 2
"""Two keys at once is a rotation overlap; more is a mistake."""

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def key_hash(presented_key: str) -> KeyHash:
    """Return the stored form of an API key: the hex SHA-256 of its UTF-8 bytes.

    This is the `sha256` value of a `keys[]` entry in clients.yaml, so it is a public contract.
    A plain digest is enough because keys are minted by the server's own `keygen` from 32 random
    bytes; there is no low-entropy secret to stretch. Comparison is the key registry's job and
    is constant-time.
    """
    return KeyHash(hashlib.sha256(presented_key.encode("utf-8")).hexdigest())


@dataclass(frozen=True, slots=True)
class KeyCredential:
    """One accepted key of a client, in stored form.

    Attributes:
        sha256: Hex SHA-256 of the key. The key itself is never stored, and the hash is kept
            out of `repr` so that it cannot wander into a log line or an error message.
        not_after: The key stops working at this instant (UTC); None means no expiry.

    Raises:
        InvalidValueError: `sha256` is not 64 lower-case hex characters. The message never
            repeats the value.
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

    Two credentials at once is how a key is rotated without downtime: add the next key, move the
    client over, remove the old one.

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
    """The parsed content of clients.yaml.

    Attributes:
        serial: Increases with every edit; shown in logs so a reload is traceable.
        entries: Every client, in file order.

    Raises:
        InvalidValueError: Two entries share a client id, a key hash or a witness pin. A shared
            hash would let one key act as two principals; a shared pin would let one press
            confirm for two clients. The message names client ids only.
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
    """It belongs to a client, but its `not_after` has passed."""

    UNKNOWN = "unknown"
    """No client has such a key."""


@dataclass(frozen=True, slots=True)
class KeyCheck:
    """The result of checking a presented key. Contains no key material.

    Attributes:
        status: What the key turned out to be.
        client: The key's owner, for VALID and for EXPIRED (so that the refusal of an expired key
            can be attributed in the audit trail). None for UNKNOWN.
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

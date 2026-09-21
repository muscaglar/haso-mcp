"""Client keys in stored form, the clients document, and the result of checking a key.

Only HASHES of keys exist here. `ClientEntry` pairs a client with its key hashes and travels only
between the key source and the key registry; everything else sees `Client` alone.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from haso_house.domain.clients import Client
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import KeyHash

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

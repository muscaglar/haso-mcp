"""Clients: who is calling and what their key opens.

`Client` is what the rest of the system sees and it never contains key material. The stored form
of keys, and the clients document that pairs clients with them, live in
`haso_house.domain.client_keys`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.entities import EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, ClientId, LabelId
from haso_house.domain.scopes import Scope

WITNESS_PIN_DOMAIN = "binary_sensor"
"""The only domain a witness pin may have.

No member of `HouseService` targets it, so a client can never press its own witness through this
server: the self-confirming pin (a light in the client's own room, say) is unrepresentable.
"""

REFUSED_WITNESS_PLATFORMS = frozenset({"mqtt", "template", "group"})
"""Platforms whose binary sensors prove nothing about a finger on a button.

An MQTT entity's state can be published by anything with a broker login, including the node being
confirmed; template and group sensors follow other entities, which may be ones a key can switch.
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

"""The node handshake: `node_hello` and what the server answers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from haso_house.domain.envelope import CONTRACT_MIN, CONTRACT_VERSION
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.json_types import JsonValue

HEARTBEAT_INTERVAL_S = 30.0
"""A node repeats `node_hello` this often; the server treats the call as its liveness signal."""

MAX_NODE_NAME_LENGTH = 64
_NODE_WORD = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")


@dataclass(frozen=True, slots=True)
class NodeManifest:
    """What a node says about itself in `node_hello`.

    Attributes:
        name: The node SOFTWARE's name, for logs; never the node's id, which comes from its
            key. Letters, digits and `._+-` only: these are the only client-supplied strings
            that reach a log line, so they cannot hold spaces, quotes or line breaks.
        version: The node software's version, for logs. Same alphabet.
        contract_min: Oldest envelope contract the node understands.
        contract_max: Newest envelope contract the node understands.

    Raises:
        InvalidValueError: A name or version outside that alphabet or longer than 64
            characters, or an inverted contract range.
    """

    name: str
    version: str
    contract_min: int
    contract_max: int

    def __post_init__(self) -> None:
        if not _NODE_WORD.fullmatch(self.name) or not _NODE_WORD.fullmatch(self.version):
            raise InvalidValueError("name and version are 1 to 64 of A-Z a-z 0-9 . _ + -")
        if not 0 < self.contract_min <= self.contract_max:
            raise InvalidValueError("need 0 < contract_min <= contract_max")

    @property
    def is_compatible(self) -> bool:
        """Whether the node's contract range overlaps the range this build serves."""
        return self.contract_min <= CONTRACT_VERSION and self.contract_max >= CONTRACT_MIN


@dataclass(frozen=True, slots=True)
class HelloReply:
    """The `detail` of a successful `node_hello`. All four fields are always present.

    A refused hello (`contract_unsupported` included) carries no `detail` at all.

    Attributes:
        contract_min: Oldest contract this server serves.
        contract_max: Newest contract this server serves.
        outbox_uri: The node's own outbox resource. Unguessable, and still token-checked. It
            lives as long as the server process, so a node adopts it from EVERY hello.
        policy_serial: The policy document in force, so a node can notice a change.
    """

    contract_min: int
    contract_max: int
    outbox_uri: str
    policy_serial: int

    def to_wire(self) -> dict[str, JsonValue]:
        """The reply as the envelope's `detail` object."""
        return {
            "contract_min": self.contract_min,
            "contract_max": self.contract_max,
            "outbox_uri": self.outbox_uri,
            "policy_serial": self.policy_serial,
        }

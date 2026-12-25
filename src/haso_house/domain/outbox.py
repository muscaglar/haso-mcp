"""Announcements queued for a node, the node_hello handshake, and the voice mount's resources."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.envelope import CONTRACT_MIN, CONTRACT_VERSION
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, JsonValue, OutboxItemId

# ------------------------------------------------------------------------------------------------
# The outbox: announcements queued for a node until it has spoken and acknowledged them.
# ------------------------------------------------------------------------------------------------

MAX_ANNOUNCEMENT_LENGTH = 300
MAX_ACK_ANSWER_LENGTH = 300
"""Longest `answer` an `outbox_ack` may carry."""
MAX_ANNOUNCEMENT_TTL_S = 3600.0
"""Longest life of an announcement, in seconds."""

MAX_OUTBOX_DEPTH = 32
"""Most unexpired announcements one node can have waiting; one more is dropped and counted."""
OUTBOX_URI_PREFIX = "house://outbox/"
"""A node's outbox resource is `house://outbox/<token>`; the token comes from `node_hello`."""


class OutboxPriority(StrEnum):
    """How an announcement competes with what the node is doing."""

    NORMAL = "normal"
    """Spoken when the node is idle; dropped quietly at its expiry."""

    HIGH = "high"
    """Spoken as soon as possible, even over media."""


class AckResult(StrEnum):
    """What the node did with an item."""

    SPOKEN = "spoken"
    """It was audible, to the end or until a person in the room cut it short."""

    SKIPPED = "skipped"
    """The node chose not to speak it (do-not-disturb, already expired on arrival)."""

    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class AnnouncementDraft:
    """One sentence to queue for one node: what a text helper said, as clients.yaml rates it.

    `tainted` is False only where the owner vouched for the helper (`announce_from[].tainted`).

    Raises:
        InvalidValueError: Empty or over-long text, or `ttl_s` outside (0, 3600] seconds.
    """

    target: ClientId
    text: str
    priority: OutboxPriority = OutboxPriority.NORMAL
    ttl_s: float = 300.0
    tainted: bool = True

    def __post_init__(self) -> None:
        if not self.text.strip() or len(self.text) > MAX_ANNOUNCEMENT_LENGTH:
            raise InvalidValueError(f"text must be 1 to {MAX_ANNOUNCEMENT_LENGTH} characters")
        if not 0 < self.ttl_s <= MAX_ANNOUNCEMENT_TTL_S:
            raise InvalidValueError(f"ttl_s must be in (0, {MAX_ANNOUNCEMENT_TTL_S:g}]")


@dataclass(frozen=True, slots=True)
class OutboxItem:
    """One queued announcement; only `client_id` can read or acknowledge it. Times are UTC.

    `tainted` is True unless the owner vouched for the helper the text came from.
    """

    item_id: OutboxItemId
    client_id: ClientId
    text: str
    priority: OutboxPriority
    created_at: datetime
    expires_at: datetime
    tainted: bool

    def is_expired(self, moment: datetime) -> bool:
        """Whether the item is past its expiry at `moment`."""
        return moment >= self.expires_at

    def to_wire(self) -> dict[str, JsonValue]:
        """The item as a node sees it in its outbox resource: exactly six keys in contract 1."""
        return {
            "id": self.item_id,
            "text": self.text,
            "priority": self.priority.value,
            "tainted": self.tainted,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class OutboxAck:
    """A node's acknowledgement: the arguments of the `outbox_ack` tool.

    `answer` is accepted and discarded: a person said it, so it is written nowhere.
    """

    item_id: OutboxItemId
    result: AckResult
    answer: str | None = None


# ------------------------------------------------------------------------------------------------
# The node handshake: `node_hello` and what the server answers.
# ------------------------------------------------------------------------------------------------

MAX_NODE_NAME_LENGTH = 64
MAX_CONTRACT_NUMBER = 1_000_000
"""Largest contract number a manifest may name: both ends of its range are logged as sent."""
_NODE_WORD = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")


@dataclass(frozen=True, slots=True)
class NodeManifest:
    """What a node says about itself in `node_hello`.

    `name` and `version` describe the node SOFTWARE and reach log lines, hence the strict alphabet.

    Raises:
        InvalidValueError: A name or version that is not 1 to 64 of `A-Z a-z 0-9 . _ + -`, or an
            inverted contract range.
    """

    name: str
    version: str
    contract_min: int
    contract_max: int

    def __post_init__(self) -> None:
        if not _NODE_WORD.fullmatch(self.name) or not _NODE_WORD.fullmatch(self.version):
            raise InvalidValueError("name and version are 1 to 64 of A-Z a-z 0-9 . _ + -")
        if not 0 < self.contract_min <= self.contract_max <= MAX_CONTRACT_NUMBER:
            raise InvalidValueError(
                f"need 0 < contract_min <= contract_max <= {MAX_CONTRACT_NUMBER}"
            )

    @property
    def is_compatible(self) -> bool:
        """Whether the node's contract range overlaps the range this build serves."""
        return self.contract_min <= CONTRACT_VERSION and self.contract_max >= CONTRACT_MIN


@dataclass(frozen=True, slots=True)
class HelloReply:
    """The `detail` of a successful `node_hello`; all five fields are always present.

    `outbox_uri` lives as long as the server process, so a node adopts it from EVERY hello.
    `client_id` is whose key the caller showed. A node that knows its own id can tell by it that it
    was given another's key, BEFORE it does something in the other's name.
    """

    contract_min: int
    contract_max: int
    outbox_uri: str
    policy_serial: int
    client_id: ClientId

    def to_wire(self) -> dict[str, JsonValue]:
        """The reply as the envelope's `detail` object."""
        return {
            "contract_min": self.contract_min,
            "contract_max": self.contract_max,
            "outbox_uri": self.outbox_uri,
            "policy_serial": self.policy_serial,
            "client_id": self.client_id,
        }


# ------------------------------------------------------------------------------------------------
# Resources: the read-only documents a voice client can fetch, and their URIs.
# ------------------------------------------------------------------------------------------------


class ContextDocument(StrEnum):
    """The fixed context resources of the voice mount; the value is the resource URI.

    All four need scope `house:read`; the outbox resource's URI comes from `node_hello` instead.
    """

    PERSONA = "house://persona"
    HOUSE_MAP = "house://map/self"
    QUIRKS = "house://quirks"
    VOCABULARY = "house://vocabulary"
    """The names the caller is likely to say: a spelling aid for a node's speech to text."""

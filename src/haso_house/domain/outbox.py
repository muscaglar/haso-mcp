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
"""Longest life of an announcement. Nothing said by a house is still worth saying an hour later."""

MAX_OUTBOX_DEPTH = 32
"""Most unexpired announcements one node can have waiting; more is refused as `outbox_full`.

Together with the lifetime cap this bounds the outbox file, whatever a looping automation does.
"""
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
    """The node tried and could not (no audio device)."""


@dataclass(frozen=True, slots=True)
class AnnouncementDraft:
    """What an automation asks to have said: the body of the announce hook.

    Attributes:
        target: The client (node) that should speak.
        text: The words. Templated by an automation, so ALWAYS treated as untrusted content.
        priority: How urgently to speak.
        ttl_s: Seconds until the announcement is no longer worth saying.

    Raises:
        InvalidValueError: Empty or over-long text, or a lifetime outside
            (0, `MAX_ANNOUNCEMENT_TTL_S`].
    """

    target: ClientId
    text: str
    priority: OutboxPriority = OutboxPriority.NORMAL
    ttl_s: float = 300.0

    def __post_init__(self) -> None:
        if not self.text.strip() or len(self.text) > MAX_ANNOUNCEMENT_LENGTH:
            raise InvalidValueError(f"text must be 1 to {MAX_ANNOUNCEMENT_LENGTH} characters")
        if not 0 < self.ttl_s <= MAX_ANNOUNCEMENT_TTL_S:
            raise InvalidValueError(f"ttl_s must be in (0, {MAX_ANNOUNCEMENT_TTL_S:g}]")


@dataclass(frozen=True, slots=True)
class OutboxItem:
    """One queued announcement.

    Attributes:
        item_id: Unique; the node acknowledges by this id.
        client_id: The node it is for. No other client can read or acknowledge it.
        text: What to say.
        priority: How urgently.
        created_at: When it was queued (UTC).
        expires_at: After this instant it is neither delivered nor spoken (UTC).
        tainted: True when the text did not originate from this server's own code. Delivering a
            tainted item taints the node's session, here and on the node.
        posted_by: The automation client that queued it.
    """

    item_id: OutboxItemId
    client_id: ClientId
    text: str
    priority: OutboxPriority
    created_at: datetime
    expires_at: datetime
    tainted: bool
    posted_by: ClientId

    def is_expired(self, moment: datetime) -> bool:
        """Whether the item is past its expiry at `moment`."""
        return moment >= self.expires_at

    def to_wire(self) -> dict[str, JsonValue]:
        """The item as a node sees it in its outbox resource.

        Exactly these six keys in contract 1: no `kind`, and no relative expiry (a node computes
        the time left from `expires_at` on its own clock).
        """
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

    Attributes:
        item_id: The item.
        result: What the node did with it.
        answer: Reserved for the deferred `ask` hook. v0.1 accepts it and DISCARDS it: it is
            something a person said, so it is written nowhere, not even to the audit log.
    """

    item_id: OutboxItemId
    result: AckResult
    answer: str | None = None


# ------------------------------------------------------------------------------------------------
# The node handshake: `node_hello` and what the server answers.
# ------------------------------------------------------------------------------------------------

HEARTBEAT_INTERVAL_S = 30.0
"""A node repeats `node_hello` this often; the server treats the call as its liveness signal."""

MAX_NODE_NAME_LENGTH = 64
MAX_CONTRACT_NUMBER = 1_000_000
"""Largest contract number a manifest may name: both ends of its range are logged as sent."""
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


# ------------------------------------------------------------------------------------------------
# Resources: the read-only documents a voice client can fetch, and their URIs.
# ------------------------------------------------------------------------------------------------


class ContextDocument(StrEnum):
    """The fixed context resources of the voice mount. The value is the resource URI.

    All three need scope `house:read`. They are text for a language model's prompt, written by the
    owner (persona, quirks) or generated by the server from what the caller may read (the map).
    The per-client outbox resource is not listed here: its URI is unguessable and comes from
    `node_hello` (see `OUTBOX_URI_PREFIX`).
    """

    PERSONA = "house://persona"
    """How the assistant should sound. Owner-written text from the server's configuration."""

    HOUSE_MAP = "house://map/self"
    """The caller's own area and the entities it may read, as a compact listing."""

    QUIRKS = "house://quirks"
    """Owner-written notes about devices that behave oddly."""

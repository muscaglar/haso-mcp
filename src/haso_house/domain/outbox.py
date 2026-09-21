"""The outbox: announcements queued for a node until it has spoken and acknowledged them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.json_types import JsonValue

MAX_ANNOUNCEMENT_LENGTH = 300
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

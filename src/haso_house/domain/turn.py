"""Turn claims: what a client says about the conversation turn that caused a call.

Claims arrive in the request `_meta` under `TURN_META_KEY`. They come from the client, so they are
never evidence in the client's favour: a claim can only RAISE the tier of a request. A missing or
malformed claim is read as the most suspicious one.

A node sends claims with the calls it makes INSIDE a turn. `node_hello`, `outbox_ack` and resource
reads are made outside any turn and normally carry none: that is expected, names no session, and
is not worth a warning or a taint metric (docs/CONTRACTS.md section 2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from haso_house.domain.ids import SessionId

TURN_META_KEY = "io.github.voice-node/turn"
"""The `_meta` key a client sends its turn claims under. A public contract; never rename it."""

MAX_SESSION_ID_LENGTH = 128
MAX_SOURCES = 16
MAX_SOURCE_LENGTH = 64
MAX_TRANSCRIPT_LENGTH = 2000


class TaintCause(StrEnum):
    """Why the server considers a session tainted. Bounded, so it is safe as a metric label."""

    CLAIMED = "claimed"
    """The client itself said so."""

    MALFORMED_CLAIM = "malformed_claim"
    """The claim was missing or unusable, which is read as the most suspicious claim."""

    OUTBOX_DELIVERY = "outbox_delivery"
    """The server delivered an announcement whose text it did not write itself."""


@dataclass(frozen=True, slots=True)
class TurnClaims:
    """The client's description of the current turn.

    Attributes:
        session_id: The client's conversation session; None when the claim was unusable.
        wake_word: True when the turn began with a wake word heard by the node.
        tainted: True when the session has consumed untrusted content (a web page, a calendar).
        sources: Opaque labels for where the session's untrusted content came from (connector
            ids or tool names, as the client chooses). Never interpreted.
        transcript: The verbatim words of the turn. The SERVER decides from this whether a value
            was stated by the person; the client is never asked.
        media_playing: Optional claim that media is audible in the room; it can only add a soft
            confirmation.
        well_formed: False when the claim was missing or malformed and defaults were assumed.
    """

    session_id: SessionId | None
    wake_word: bool
    tainted: bool
    sources: tuple[str, ...]
    transcript: str
    media_playing: bool = False
    well_formed: bool = True

    @classmethod
    def untrusted(cls) -> TurnClaims:
        """The claim assumed when none usable was sent: tainted, no wake word, no transcript."""
        return cls(
            session_id=None,
            wake_word=False,
            tainted=True,
            sources=(),
            transcript="",
            well_formed=False,
        )

    @classmethod
    def attended(cls, transcript: str = "") -> TurnClaims:
        """The claim of a clean turn that began with a wake word, outside any session.

        Used ONLY to ask policy a hypothetical question (`policy_explain`, the reach generator), so
        that the answer shows the tier and not an incidental taint. Never built for a real call:
        those claims come from the client, through `from_meta`.
        """
        return cls(
            session_id=None, wake_word=True, tainted=False, sources=(), transcript=transcript
        )

    @classmethod
    def from_meta(cls, value: object) -> TurnClaims:
        """Parse the value found under `TURN_META_KEY`. Never raises.

        Every one of `session_id`, `wake_word`, `tainted`, `sources` and `transcript` must be
        present with the right type and within its size limit. Anything else, including a missing
        key (`value` is None), yields `TurnClaims.untrusted()`.
        """
        if not isinstance(value, Mapping):
            return cls.untrusted()
        claims = cast("Mapping[object, object]", value)
        session_id = claims.get("session_id")
        transcript = claims.get("transcript")
        sources = _sources(claims.get("sources"))
        flags = [claims.get("wake_word"), claims.get("tainted"), claims.get("media_playing", False)]
        if (
            not isinstance(session_id, str)
            or not 0 < len(session_id) <= MAX_SESSION_ID_LENGTH
            or not isinstance(transcript, str)
            or len(transcript) > MAX_TRANSCRIPT_LENGTH
            or sources is None
            or not all(isinstance(flag, bool) for flag in flags)
        ):
            return cls.untrusted()
        return cls(
            session_id=SessionId(session_id),
            wake_word=flags[0] is True,
            tainted=flags[1] is True,
            sources=sources,
            transcript=transcript,
            media_playing=flags[2] is True,
        )


def _sources(value: object) -> tuple[str, ...] | None:
    if isinstance(value, str) or not isinstance(value, Sequence):
        return None
    items = cast("Sequence[object]", value)
    if len(items) > MAX_SOURCES:
        return None
    names = [item for item in items if isinstance(item, str) and len(item) <= MAX_SOURCE_LENGTH]
    return tuple(names) if len(names) == len(items) else None

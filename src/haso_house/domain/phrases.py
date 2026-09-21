"""Server-authored wording for every reason code (en-GB).

A voice client speaks `say` verbatim and never writes house wording of its own, so the sentences
live here, next to the codes they explain, and stay consistent across tools. They are short,
contain no entity ids, and never reveal whether something outside the caller's scope exists.
Application services may pass more specific wording; these are the defaults.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from haso_house.domain.reasons import ReasonCode

_NOT_ALLOWED = "Sorry, I'm not able to do that from here."
_CONFIRM_FAILED = "That wasn't confirmed, so I've left things as they are."
_CONFIRM_LATE = "I didn't get a confirmation in time, so I've left it."

DEFAULT_SAY: Mapping[ReasonCode, str] = MappingProxyType(
    {
        ReasonCode.SCOPE_MISSING: _NOT_ALLOWED,
        ReasonCode.CLIENT_SUSPENDED: _NOT_ALLOWED,
        ReasonCode.RATE_LIMITED: "That's a lot of requests. Give me a moment and try again.",
        ReasonCode.TAINTED_SESSION: "Ask me again after the wake word and I'll do it.",
        ReasonCode.NEVER_TIER: "That's something I never control by voice.",
        ReasonCode.OUT_OF_SCOPE: _NOT_ALLOWED,
        ReasonCode.TOO_MANY_TARGETS: "That would change too many things at once. Try one room.",
        ReasonCode.INVALID_ARGUMENTS: "I didn't understand that request.",
        ReasonCode.UNSUPPORTED_ACTION: "That isn't something that device can do.",
        ReasonCode.UNKNOWN_ROUTINE: "I don't know that routine.",
        ReasonCode.IDEMPOTENCY_CONFLICT: "I didn't understand that request.",
        ReasonCode.CONTRACT_UNSUPPORTED: "This speaker needs an update to use the house.",
        ReasonCode.OUTBOX_ITEM_UNKNOWN: "I couldn't find that message.",
        ReasonCode.OUTBOX_FULL: "That speaker has too many messages waiting.",
        ReasonCode.UNKNOWN_CLIENT: "I don't know that speaker.",
        ReasonCode.CHALLENGE_UNKNOWN: _CONFIRM_FAILED,
        ReasonCode.CHALLENGE_EXPIRED: _CONFIRM_LATE,
        ReasonCode.CHALLENGE_MISMATCH: _CONFIRM_FAILED,
        ReasonCode.CHALLENGE_ROUNDS_EXCEEDED: _CONFIRM_LATE,
        ReasonCode.CHALLENGE_MINT_LIMITED: "Too many confirmations for now. Try again shortly.",
        ReasonCode.CONFIRMATION_DECLINED: "Okay, I've left it.",
        ReasonCode.CONFIRMATION_UNSUPPORTED: "That needs a confirmation this speaker can't give.",
        ReasonCode.POLICY_CHANGED: "Something changed while I was waiting. Please ask again.",
        ReasonCode.WITNESS_UNAVAILABLE: "That needs the confirm button, which I can't see now.",
        ReasonCode.SOFT_CONFIRMATION_REQUIRED: "Shall I go ahead?",
        ReasonCode.WITNESS_REQUIRED: "Press the confirm button and I'll do it.",
        ReasonCode.HOUSE_UNAVAILABLE: "The house isn't answering right now.",
        ReasonCode.HOUSE_NOT_SYNCED: "The house isn't answering right now.",
        ReasonCode.EXECUTION_FAILED: "I tried, but it didn't respond.",
        ReasonCode.HISTORY_UNAVAILABLE: "I can't look that up right now.",
        ReasonCode.AUDIT_UNAVAILABLE: "I can't do that safely right now. Please try again shortly.",
        ReasonCode.SOME_CALLS_FAILED: "I did some of that, but not everything responded.",
        ReasonCode.NO_MATCH: "I couldn't find anything like that.",
        ReasonCode.NOT_RECOGNISED: "",
        ReasonCode.NOT_ACTIONABLE: "",
    }
)
"""Default `say` per reason. An empty string means "say nothing": the client falls through."""


def say_for(reason: ReasonCode) -> str | None:
    """Return the default wording for `reason`, or None when the client should stay silent."""
    return DEFAULT_SAY[reason] or None

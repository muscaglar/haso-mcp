"""What every tool returns: reason codes, their server-authored wording and the ToolEnvelope."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain.errors import EnvelopeFormatError, InvalidValueError
from haso_house.domain.ids import JsonObject, JsonValue, frozen_object

# ------------------------------------------------------------------------------------------------
# Reason codes: the stable machine-readable explanation inside a `ToolEnvelope`.
#
# A client branches on these strings, so they are a public contract: a code may be added, never
# renamed or reused. Each code belongs to exactly one envelope status (`REASON_STATUS`,
# below), and docs/CONTRACTS.md lists which tool can return which code.
# ------------------------------------------------------------------------------------------------


class ReasonCode(StrEnum):
    """Why a call ended the way it did."""

    # refused: the caller is not allowed to ask for this
    SCOPE_MISSING = "scope_missing"
    CLIENT_SUSPENDED = "client_suspended"
    RATE_LIMITED = "rate_limited"
    TAINTED_SESSION = "tainted_session"
    NEVER_TIER = "never_tier"
    OUT_OF_SCOPE = "out_of_scope"
    TOO_MANY_TARGETS = "too_many_targets"
    # refused: the request itself is unusable
    INVALID_ARGUMENTS = "invalid_arguments"
    UNSUPPORTED_ACTION = "unsupported_action"
    UNKNOWN_ROUTINE = "unknown_routine"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    CONTRACT_UNSUPPORTED = "contract_unsupported"
    OUTBOX_ITEM_UNKNOWN = "outbox_item_unknown"
    OUTBOX_FULL = "outbox_full"
    UNKNOWN_CLIENT = "unknown_client"
    # refused: a confirmation did not complete
    CHALLENGE_UNKNOWN = "challenge_unknown"
    CHALLENGE_EXPIRED = "challenge_expired"
    CHALLENGE_MISMATCH = "challenge_mismatch"
    CHALLENGE_ROUNDS_EXCEEDED = "challenge_rounds_exceeded"
    CHALLENGE_MINT_LIMITED = "challenge_mint_limited"
    CONFIRMATION_DECLINED = "confirmation_declined"
    CONFIRMATION_UNSUPPORTED = "confirmation_unsupported"
    POLICY_CHANGED = "policy_changed"
    WITNESS_UNAVAILABLE = "witness_unavailable"
    # needs_confirmation
    SOFT_CONFIRMATION_REQUIRED = "soft_confirmation_required"
    WITNESS_REQUIRED = "witness_required"
    # unavailable: nothing was wrong with the request; the house could not serve it
    HOUSE_UNAVAILABLE = "house_unavailable"
    HOUSE_NOT_SYNCED = "house_not_synced"
    EXECUTION_FAILED = "execution_failed"
    HISTORY_UNAVAILABLE = "history_unavailable"
    AUDIT_UNAVAILABLE = "audit_unavailable"
    # partial
    SOME_CALLS_FAILED = "some_calls_failed"
    # miss: understood, but nothing in the house matched
    NO_MATCH = "no_match"
    NOT_RECOGNISED = "not_recognised"
    NOT_ACTIONABLE = "not_actionable"


# ------------------------------------------------------------------------------------------------
# Server-authored wording for every reason code (en-GB).
#
# A voice client speaks `say` verbatim and never writes house wording of its own, so the sentences
# live here, next to the codes they explain, and stay consistent across tools. They are short,
# contain no entity ids, and never reveal whether something outside the caller's scope exists.
# Application services may pass more specific wording; these are the defaults.
# ------------------------------------------------------------------------------------------------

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


# ------------------------------------------------------------------------------------------------
# The ToolEnvelope: the one shape every tool returns, and its contract version.
# ------------------------------------------------------------------------------------------------

CONTRACT_VERSION = 1
"""The contract this build speaks. Stamped into every envelope and announced by `node_hello`."""

CONTRACT_MIN = 1
"""The oldest contract this build still serves. Changes to a contract are additive only."""

ENVELOPE_META_KEY = "io.github.haso-mcp/envelope"
"""The result `_meta` key that carries the envelope on a confirmation round (no tool result).

Set on BOTH kinds of round. On a witness round its `say` is the only place the prompt travels.
"""


class EnvelopeStatus(StrEnum):
    """How a call ended. Exhaustive: a client can switch on it."""

    OK = "ok"
    """Done, completely."""

    PARTIAL = "partial"
    """Some of it was done; `detail` says which part."""

    REFUSED = "refused"
    """The server decided not to. Retrying the same call will not help."""

    NEEDS_CONFIRMATION = "needs_confirmation"
    """A confirmation round is open; see the confirmation protocol."""

    UNAVAILABLE = "unavailable"
    """The request was fine but the house could not serve it. Retrying later may help."""

    MISS = "miss"
    """Understood, but nothing matched. On the fast path: fall through to the language model."""


_S = EnvelopeStatus
_R = ReasonCode
_NEEDS = (_R.SOFT_CONFIRMATION_REQUIRED, _R.WITNESS_REQUIRED)
_UNAVAILABLE = (
    _R.HOUSE_UNAVAILABLE,
    _R.HOUSE_NOT_SYNCED,
    _R.EXECUTION_FAILED,
    _R.HISTORY_UNAVAILABLE,
    _R.AUDIT_UNAVAILABLE,
)
_MISS = (_R.NO_MATCH, _R.NOT_RECOGNISED, _R.NOT_ACTIONABLE)
_BY_STATUS = {
    **dict.fromkeys(_NEEDS, _S.NEEDS_CONFIRMATION),
    **dict.fromkeys(_UNAVAILABLE, _S.UNAVAILABLE),
    **dict.fromkeys(_MISS, _S.MISS),
    _R.SOME_CALLS_FAILED: _S.PARTIAL,
}

REASON_STATUS: Mapping[ReasonCode, EnvelopeStatus] = MappingProxyType(
    {reason: _BY_STATUS.get(reason, _S.REFUSED) for reason in ReasonCode}
)
"""The one status each reason code may appear with. Every code not listed above is a refusal."""


@dataclass(frozen=True, slots=True)
class ToolEnvelope:
    """The connector-neutral result of every tool.

    Attributes:
        status: How the call ended.
        say: Server-authored text a voice client may speak verbatim. None means stay silent.
        detail: Opaque data for the client's language model; its shape per tool is in CONTRACTS.md.
        reason: Stable machine code. Required for every status except `ok`.
        contract: The contract version the envelope was written for.

    Raises:
        InvalidValueError: The reason is missing, or belongs to another status.
    """

    status: EnvelopeStatus
    say: str | None = None
    detail: JsonObject | None = None
    reason: ReasonCode | None = None
    contract: int = CONTRACT_VERSION

    def __post_init__(self) -> None:
        if self.reason is None:
            if self.status is not EnvelopeStatus.OK:
                raise InvalidValueError(f"status {self.status.value} needs a reason")
        elif REASON_STATUS[self.reason] is not self.status:
            raise InvalidValueError(f"{self.reason.value} cannot explain {self.status.value}")
        if self.detail is not None:
            object.__setattr__(self, "detail", frozen_object(self.detail))

    @classmethod
    def ok(cls, say: str | None = None, detail: JsonObject | None = None) -> ToolEnvelope:
        """Build the envelope of a call that was carried out completely."""
        return cls(EnvelopeStatus.OK, say=say, detail=detail)

    @classmethod
    def because(
        cls, reason: ReasonCode, *, say: str | None = None, detail: JsonObject | None = None
    ) -> ToolEnvelope:
        """Build any non-`ok` envelope: the status follows from the reason.

        When `say` is omitted the default wording of the reason is used, so that refusals sound
        the same whichever tool produced them.
        """
        wording = say if say is not None else say_for(reason)
        return cls(REASON_STATUS[reason], say=wording, detail=detail, reason=reason)

    @classmethod
    def silent(cls, reason: ReasonCode, detail: JsonObject | None = None) -> ToolEnvelope:
        """Build a non-`ok` envelope with NO `say`, whatever the reason's default wording is.

        The fast path uses it for every miss: the words go on to the client's language model, so
        the speaker must not say "I couldn't find anything like that" first.
        """
        return cls(REASON_STATUS[reason], say=None, detail=detail, reason=reason)

    def to_wire(self) -> dict[str, JsonValue]:
        """Return the JSON object sent to clients. Absent optional fields are omitted."""
        wire: dict[str, JsonValue] = {"contract": self.contract, "status": self.status.value}
        if self.say is not None:
            wire["say"] = self.say
        if self.detail is not None:
            wire["detail"] = dict(self.detail)
        if self.reason is not None:
            wire["reason"] = self.reason.value
        return wire

    @classmethod
    def from_wire(cls, wire: object) -> ToolEnvelope:
        """Parse a wire object back into an envelope.

        Raises:
            EnvelopeFormatError: Not an object, an unknown status or reason, a wrongly typed
                field, or a contract version outside `CONTRACT_MIN..CONTRACT_VERSION`.
        """
        if not isinstance(wire, Mapping):
            raise EnvelopeFormatError("an envelope is a JSON object")
        fields = cast("Mapping[str, JsonValue]", wire)
        contract = fields.get("contract")
        if type(contract) is not int or not CONTRACT_MIN <= contract <= CONTRACT_VERSION:
            raise EnvelopeFormatError(f"unsupported contract version: {contract!r}")
        say = fields.get("say")
        detail = fields.get("detail")
        if not isinstance(say, str | None) or not isinstance(detail, Mapping | None):
            raise EnvelopeFormatError("say must be a string and detail an object")
        try:
            reason = fields.get("reason")
            return cls(
                status=EnvelopeStatus(fields.get("status")),
                say=say,
                detail=cast("JsonObject | None", detail),
                reason=None if reason is None else ReasonCode(reason),
                contract=contract,
            )
        except ValueError as error:
            raise EnvelopeFormatError(str(error)) from error

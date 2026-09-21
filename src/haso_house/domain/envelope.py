"""The ToolEnvelope: the one shape every tool returns, and its contract version.

Clients never interpret house results. They read `status` and `reason` (stable codes), speak `say`
verbatim if they have a voice, and hand `detail` to their language model as opaque data. The wire
form is fixed by `to_wire` and documented in docs/CONTRACTS.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain.errors import EnvelopeFormatError, InvalidValueError
from haso_house.domain.json_types import JsonObject, JsonValue, frozen_object
from haso_house.domain.phrases import say_for
from haso_house.domain.reasons import ReasonCode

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

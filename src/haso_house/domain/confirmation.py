"""Confirmation rounds: what an adapter tells a use case about a retry, and what it gets back.

A confirmed action takes more than one call. The first call is answered "needs confirmation"; the
client retries THE SAME call until it completes. The transport details (how the challenge id is
sealed and echoed, how a yes or no travels) belong to the adapter. These types carry only what the
application services need, so the core stays protocol-agnostic. docs/CONTRACTS.md describes the
rounds as a client sees them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.challenges import Challenge, ConfirmationKind
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ChallengeId
from haso_house.domain.reasons import ReasonCode


class SoftAnswer(StrEnum):
    """The client's answer to a soft confirmation."""

    ACCEPTED = "accepted"
    """The person confirmed (a spoken code word, a knob press)."""

    DECLINED = "declined"
    """The person said no, or the client cancelled the question."""


@dataclass(frozen=True, slots=True)
class ConfirmationRound:
    """Where a call stands in the confirmation protocol, as the adapter read it off the transport.

    Attributes:
        supported: False when the transport cannot carry a second round (a legacy-era client).
            The use case then refuses with `confirmation_unsupported` instead of minting a
            challenge nobody could answer. An adapter decides it from the protocol era ALONE: no
            client capability is required.
        challenge_id: The challenge this call retries; None on a first call. The adapter only
            passes an id it has verified came from this server, for this client, tool and
            arguments. The challenge ledger still treats it as untrusted.
        answer: The client's answer to a soft confirmation; None when it sent none (always, for a
            witness challenge: a client cannot answer those, it can only wait).
    """

    supported: bool = True
    challenge_id: ChallengeId | None = None
    answer: SoftAnswer | None = None

    def __post_init__(self) -> None:
        if self.answer is not None and self.challenge_id is None:
            raise InvalidValueError("an answer needs the challenge it answers")

    @property
    def is_retry(self) -> bool:
        """True when the call continues an open challenge."""
        return self.challenge_id is not None


_REASON_OF = {
    ConfirmationKind.SOFT: ReasonCode.SOFT_CONFIRMATION_REQUIRED,
    ConfirmationKind.WITNESS: ReasonCode.WITNESS_REQUIRED,
}


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    """A use case's answer "not yet": the challenge to carry, and what to tell the client.

    Attributes:
        challenge: The open challenge. The adapter seals `challenge.challenge_id` into the state
            the client must echo; nothing else about the challenge leaves the server.
        envelope: What the client sees this round: status `needs_confirmation`, the reason that
            names the kind, and `say` holding the server-authored prompt.

    Raises:
        InvalidValueError: The envelope is not a `needs_confirmation` of the challenge's kind.
    """

    challenge: Challenge
    envelope: ToolEnvelope

    def __post_init__(self) -> None:
        expected = _REASON_OF[self.challenge.binding.kind]
        if self.envelope.status is not EnvelopeStatus.NEEDS_CONFIRMATION:
            raise InvalidValueError("a pending confirmation carries a needs_confirmation envelope")
        if self.envelope.reason is not expected:
            raise InvalidValueError(f"expected reason {expected.value} for this challenge")

    @classmethod
    def of(cls, challenge: Challenge, now: datetime) -> PendingConfirmation:
        """Build the standard answer for `challenge`: its prompt, its kind, and the time left.

        `detail` is `{"kind": "soft" | "witness", "expires_in_s": whole seconds, never negative}`.
        """
        kind = challenge.binding.kind
        left = max(0, round((challenge.deadline - now).total_seconds()))
        detail = {"kind": kind.value, "expires_in_s": left}
        envelope = ToolEnvelope.because(_REASON_OF[kind], say=challenge.prompt, detail=detail)
        return cls(challenge, envelope)


type ToolOutcome = ToolEnvelope | PendingConfirmation
"""What an actuating use case returns: a final envelope, or "retry once confirmed"."""

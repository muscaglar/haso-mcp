"""Confirmation: proofs and witnessed evidence, single-use challenges, and the rounds of a retry."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.calls import EntryPoint
from haso_house.domain.entities import EntityRef
from haso_house.domain.envelope import EnvelopeStatus, ReasonCode, ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import (
    ArgsDigest,
    ChallengeId,
    ClientId,
    EntityId,
    PolicyHash,
    SessionId,
)

# ------------------------------------------------------------------------------------------------
# Proof that a confirmation happened: a soft answer from the client, or witnessed evidence.
# ------------------------------------------------------------------------------------------------


class EventOrigin(StrEnum):
    """Where Home Assistant says an event came from; only LOCAL events count as evidence.

    A REMOTE event can be injected by anyone who holds an integration's webhook credentials.
    """

    LOCAL = "local"
    REMOTE = "remote"


class EvidenceKind(StrEnum):
    """The kinds of witness this version understands."""

    ENTITY_EDGE = "entity_edge"
    """An off-to-on edge of the entity pinned to the client by platform and unique id."""


@dataclass(frozen=True, slots=True)
class Evidence:
    """Something the SERVER observed through Home Assistant that shows a person confirmed.

    Never built from anything a client sent; only `haso_house.witness` constructs one.

    Attributes:
        witness: The pinned identity that was observed.
        entity_id: The entity id that identity carried when observed, for the audit record.
        observed_at: When Home Assistant fired the event (UTC).
    """

    kind: EvidenceKind
    client_id: ClientId
    witness: EntityRef
    entity_id: EntityId
    observed_at: datetime
    origin: EventOrigin


@dataclass(frozen=True, slots=True)
class SoftConfirmation:
    """The client's own "yes" to a soft confirmation; accepted for the KEY_ALONE tier only.

    It defeats a television talking to the node, not a compromised node.
    """

    challenge_id: ChallengeId
    accepted_at: datetime


type ConfirmationProof = SoftConfirmation | Evidence
"""What the challenge ledger hands back when a challenge is consumed."""


@dataclass(frozen=True, slots=True)
class DebouncedPress:
    """A genuine press that came too soon after the button's last release. It proves NOTHING.

    It passed every other rule of its witness, so whoever pressed is owed "Press once more.".
    """

    client_id: ClientId
    observed_at: datetime


# ------------------------------------------------------------------------------------------------
# Confirmation challenges: a server-minted, single-use promise to act once confirmed.
# ------------------------------------------------------------------------------------------------

DEFAULT_CHALLENGE_TTL_S = 45.0
"""How long a person has to confirm, in seconds."""

MAX_CHALLENGE_TTL_S = 60.0
"""The longest deadline any configuration may set, in seconds."""

LONG_POLL_S = 10.0
"""Seconds one retry of a WITNESS challenge waits for evidence; never past the deadline."""

EVIDENCE_CLOCK_TOLERANCE_S = 1.0
"""Seconds Home Assistant may date a press ahead of the server's clock.

One bound for every layer that checks evidence, so they cannot disagree about a press.
"""

MAX_CHALLENGE_ROUNDS = 8
"""Most retries of one challenge; more is refused as `challenge_rounds_exceeded`."""

STATE_SEAL_TTL_S = MAX_CHALLENGE_TTL_S + LONG_POLL_S
"""Seconds an adapter lets a sealed confirmation state live; the ledger's deadline still rules."""


class ConfirmationKind(StrEnum):
    """Who has to confirm."""

    SOFT = "soft"
    """The client asks the person (a spoken code word, a knob press) and answers yes or no."""

    WITNESS = "witness"
    """The server waits for evidence it observes itself; the client only retries."""


@dataclass(frozen=True, slots=True)
class ChallengeBinding:
    """Everything a challenge is bound to; a retry must present the same binding.

    `entity_ids` are sorted; another `policy_hash` at confirm time refuses the action.
    """

    client_id: ClientId
    tool: EntryPoint
    args_digest: ArgsDigest
    kind: ConfirmationKind
    entity_ids: tuple[EntityId, ...]
    policy_hash: PolicyHash
    session_id: SessionId | None = None
    """The conversation that asked; None when its turn claim was unusable. While a WITNESS
    challenge is open, only a request of the same session may replace it: a press answers the
    question a person HEARD, which another holder of the key must not swap for its own."""


@dataclass(frozen=True, slots=True)
class Challenge:
    """One pending confirmation.

    Evidence must be observed after `minted_at`; `deadline` is the only authority on expiry (UTC).
    """

    challenge_id: ChallengeId
    binding: ChallengeBinding
    minted_at: datetime
    deadline: datetime
    prompt: str

    def is_expired(self, moment: datetime) -> bool:
        """Whether the deadline has passed at `moment`."""
        return moment >= self.deadline


@dataclass(frozen=True, slots=True)
class ConfirmedChallenge:
    """A consumed challenge with the proof that closed it; produced by the ledger only.

    The proof is `Evidence` for a WITNESS challenge and a `SoftConfirmation` for a SOFT one.
    """

    challenge: Challenge
    proof: ConfirmationProof
    rounds: int = 1


# ------------------------------------------------------------------------------------------------
# Confirmation rounds: what an adapter tells a use case about a retry, and what it gets back.
# ------------------------------------------------------------------------------------------------


class SoftAnswer(StrEnum):
    """The client's answer to a soft confirmation."""

    ACCEPTED = "accepted"

    DECLINED = "declined"
    """The person said no, or the client cancelled the question."""


@dataclass(frozen=True, slots=True)
class ConfirmationRound:
    """Where a call stands in the confirmation protocol, as the adapter read it off the transport.

    Attributes:
        supported: False when the transport cannot carry a second round (decided by protocol era).
        challenge_id: The challenge this call retries; verified by the adapter, still untrusted.
        answer: The client's soft answer; always None for a witness challenge.

    Raises:
        InvalidValueError: An answer without the challenge it answers.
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

PRESS_ONCE_MORE = "Press once more."
"""What ONE held round of a WITNESS challenge says after a press that only the debounce rejected."""


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    """A use case's answer "not yet": the challenge to carry, and what to tell the client.

    Only `challenge.challenge_id` leaves the server, sealed by the adapter.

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
    def of(
        cls, challenge: Challenge, now: datetime, *, press_again: bool = False
    ) -> PendingConfirmation:
        """Build the standard answer for `challenge`: its prompt, its kind, whole seconds left.

        `press_again`: this round says `PRESS_ONCE_MORE` in place of the prompt.
        """
        kind = challenge.binding.kind
        left = max(0, round((challenge.deadline - now).total_seconds()))
        detail = {"kind": kind.value, "expires_in_s": left}
        say = PRESS_ONCE_MORE if press_again else challenge.prompt
        envelope = ToolEnvelope.because(_REASON_OF[kind], say=say, detail=detail)
        return cls(challenge, envelope)


type ToolOutcome = ToolEnvelope | PendingConfirmation
"""What an actuating use case returns: a final envelope, or "retry once confirmed"."""

"""Confirmation: proofs and witnessed evidence, single-use challenges, and the rounds of a retry."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.calls import EntryPoint
from haso_house.domain.entities import EntityRef
from haso_house.domain.envelope import EnvelopeStatus, ReasonCode, ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, EntityId, PolicyHash

# ------------------------------------------------------------------------------------------------
# Proof that a confirmation happened: a soft answer from the client, or witnessed evidence.
# ------------------------------------------------------------------------------------------------


class EventOrigin(StrEnum):
    """Where Home Assistant says an event came from.

    Only LOCAL events count as evidence. A REMOTE event can be injected by anyone who holds an
    integration's webhook credentials, so it proves nothing about a person being in the room.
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

    It is never built from anything a client sent. ONLY `haso_house.witness` constructs one (a
    meta-test enforces that), after checking every evidence rule: pinned entity, off-to-on edge
    from a real `off`, the entity available beforehand, LOCAL origin, confirmed against live
    state. The challenge ledger additionally requires `observed_at` to fall between the
    challenge's mint and its deadline, and is the only thing that hands evidence onwards (inside
    a `ConfirmedChallenge`). The policy engine and `ApprovedAction` still check that it belongs to
    the approved client and its pin, is LOCAL and is fresh: three layers, none trusting another.

    Attributes:
        kind: Which kind of witness produced it.
        client_id: The client whose pinned witness this is.
        witness: The pinned identity that was observed.
        entity_id: The entity id that identity carried when observed (for the audit record).
        observed_at: When Home Assistant fired the event (UTC).
        origin: Always LOCAL for accepted evidence; recorded so the audit trail can show it.
    """

    kind: EvidenceKind
    client_id: ClientId
    witness: EntityRef
    entity_id: EntityId
    observed_at: datetime
    origin: EventOrigin


@dataclass(frozen=True, slots=True)
class SoftConfirmation:
    """The client's own "yes" to a soft confirmation.

    It shows only that the client answered. It defeats a television talking to the node; it does
    not defeat a compromised node, which is why it is accepted for the KEY_ALONE tier only.
    """

    challenge_id: ChallengeId
    accepted_at: datetime


type ConfirmationProof = SoftConfirmation | Evidence
"""What the challenge ledger hands back when a challenge is consumed."""


# ------------------------------------------------------------------------------------------------
# Confirmation challenges: a server-minted, single-use promise to act once confirmed.
# ------------------------------------------------------------------------------------------------

DEFAULT_CHALLENGE_TTL_S = 45.0
"""How long a person has to confirm."""

MAX_CHALLENGE_TTL_S = 60.0
"""The longest deadline any configuration may set."""

LONG_POLL_S = 10.0
"""How long one retry of a WITNESS challenge waits for evidence before answering "still waiting".

Never past the deadline. With up to 15 s of execution after it, one retry can take 25 s, which is
why docs/CONTRACTS.md asks clients for a request timeout above that.
"""

EVIDENCE_CLOCK_TOLERANCE_S = 1.0
"""How far ahead of the server's clock Home Assistant may date a press before it is refused.

One bound for all three layers that check evidence (the ledger, the policy engine, the approval):
with different bounds the ledger would consume a challenge that the engine then refuses.
"""

MAX_CHALLENGE_ROUNDS = 8
"""Most retries of one challenge; more is refused as `challenge_rounds_exceeded`."""

STATE_SEAL_TTL_S = MAX_CHALLENGE_TTL_S + LONG_POLL_S
"""How long an adapter lets a sealed confirmation state live: one deadline plus one long-poll.

The challenge ledger's deadline is the only authority on expiry. This bound only stops a stale
state from being replayed for minutes as a free, unauthenticated-looking call.
"""


class ConfirmationKind(StrEnum):
    """Who has to confirm."""

    SOFT = "soft"
    """The client asks the person (a spoken code word, a knob press) and answers yes or no."""

    WITNESS = "witness"
    """The server waits for evidence it observes itself; the client only retries."""


@dataclass(frozen=True, slots=True)
class ChallengeBinding:
    """Everything a challenge is bound to. A retry must present the same binding.

    Attributes:
        client_id: Only this client may answer.
        tool: Only through this tool.
        args_digest: Only with these arguments.
        kind: Which confirmation is awaited.
        entity_ids: The resolved targets at mint time, sorted.
        policy_hash: The decision at mint time. If re-evaluation at confirm time gives another
            hash (a label changed, an entity moved, the policy was reloaded) the action is refused.
    """

    client_id: ClientId
    tool: EntryPoint
    args_digest: ArgsDigest
    kind: ConfirmationKind
    entity_ids: tuple[EntityId, ...]
    policy_hash: PolicyHash


@dataclass(frozen=True, slots=True)
class Challenge:
    """One pending confirmation.

    Attributes:
        challenge_id: Unguessable; the only thing the client holds (sealed in `request_state`).
        binding: What the challenge is bound to.
        minted_at: Evidence must be observed after this instant (UTC).
        deadline: The ONLY authority on expiry (UTC); no seal or client timer can extend it.
        prompt: The server-authored sentence describing what will happen once confirmed.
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
    """A challenge that was consumed, with the proof that closed it. Produced by the ledger only.

    The caller never supplies the proof: for a WITNESS challenge it is the evidence the ledger
    itself accepted from the witness watcher, for a SOFT challenge it is stamped by the ledger
    when the use case reports the client's yes. A use case therefore has no way to present
    evidence of its own making, or evidence that belongs to another client or challenge.

    Attributes:
        challenge: The challenge, with the binding to compare the re-evaluation against.
        proof: `Evidence` for a WITNESS challenge, a `SoftConfirmation` for a SOFT one.
        rounds: How many retries it took.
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

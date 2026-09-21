"""Confirmation challenges: a server-minted, single-use promise to act once confirmed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import ConfirmationProof
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, EntityId, PolicyHash

DEFAULT_CHALLENGE_TTL_S = 45.0
"""How long a person has to confirm."""

MAX_CHALLENGE_TTL_S = 60.0
"""The longest deadline any configuration may set."""

LONG_POLL_S = 10.0
"""How long one retry of a WITNESS challenge waits for evidence before answering "still waiting".

Never past the deadline. With up to 15 s of execution after it, one retry can take 25 s, which is
why docs/CONTRACTS.md asks clients for a request timeout above that.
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

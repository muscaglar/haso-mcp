"""Ports of the confirmation path: the challenge ledger and the inbox evidence arrives through.

All of it is in-process state on one event loop (the server runs exactly one worker), so the
synchronous methods here are atomic by construction: nothing else runs between two statements
that have no `await` between them.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain.challenges import Challenge, ChallengeBinding, ConfirmedChallenge
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import HasoError
from haso_house.domain.evidence import Evidence
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId


class ChallengeError(HasoError):
    """Base of the ways a confirmation retry can fail. Each maps to one refusal reason code."""


class ChallengeUnknownError(ChallengeError):
    """No such pending challenge: never issued, consumed, cancelled or superseded."""


class ChallengeExpiredError(ChallengeError):
    """The challenge's deadline has passed. The ledger's clock is the only authority on that."""


class ChallengeMismatchError(ChallengeError):
    """The retry does not fit the challenge.

    It came from another client, through another tool or with other arguments; or the challenge
    was asked to close without the confirmation its kind needs.
    """


class ChallengeRoundsExceededError(ChallengeError):
    """The challenge was retried more often than `MAX_CHALLENGE_ROUNDS`."""


class ChallengeLedger(Protocol):
    """Pending confirmations, as the use cases see them (`haso_house.challenges.ChallengeBook`).

    An allow-list, not a consumed-set: an id the ledger does not hold is refused, whatever the
    client presents. At most one challenge is pending per client. The ledger is also the ONLY
    source of a confirmation proof: `consume` hands back the evidence the ledger itself accepted,
    so a caller cannot present evidence of its own.
    """

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Mint a challenge with an unguessable id and the policy's time limit as its deadline.

        Any challenge the same client still had pending is cancelled: the newest request wins.
        The mint-rate cap is the caller's job (`RateLimiter.try_mint`), asked for first. The
        method is called `issue` because a meta-test reserves `.mint(` for `ApprovalMinter`.
        """
        ...

    def retry(
        self, challenge_id: ChallengeId, client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
    ) -> Challenge:
        """Return the pending challenge a retry refers to, and count the round.

        Raises:
            ChallengeUnknownError: The ledger holds no such challenge.
            ChallengeExpiredError: Its deadline has passed (it is dropped).
            ChallengeMismatchError: Client, tool or argument digest differ from the binding.
            ChallengeRoundsExceededError: Too many retries (it is dropped).
        """
        ...

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        """Wait up to `timeout_s`, and never past the deadline, for evidence to be accepted.

        Returns True at once when the challenge already holds evidence, and False on timeout, at
        the deadline, or when the challenge is no longer pending. The wait runs on the injected
        clock; cancelling the waiter leaves nothing behind.
        """
        ...

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        """Close the challenge for good and return it with its proof. Single use.

        A WITNESS challenge closes only when it holds accepted evidence, which becomes the proof.
        A SOFT challenge is closed by the use case once the client answered yes; the ledger
        stamps the `SoftConfirmation` itself. The caller then re-resolves, re-evaluates with the
        proof, and refuses when the policy hash or the entity ids differ from the binding.

        Raises:
            ChallengeUnknownError: Not pending (already consumed, cancelled, superseded).
            ChallengeExpiredError: The deadline has passed.
            ChallengeMismatchError: A WITNESS challenge that holds no evidence.
        """
        ...

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Drop a challenge: the person declined, or the client was revoked. Unknown ids pass."""
        ...


class EvidenceInbox(Protocol):
    """Where the witness watcher hands in what it saw. Implemented by the same `ChallengeBook`.

    A separate port on purpose: the watcher can offer evidence and do nothing else. It cannot
    issue, read or consume a challenge.
    """

    def offer(self, evidence: Evidence) -> bool:
        """Hand in evidence. Returns whether a pending challenge accepted it.

        It is accepted only by a pending WITNESS challenge of `evidence.client_id` whose mint is
        strictly before `evidence.observed_at` and whose deadline is after it. A press BEFORE the
        request therefore proves nothing, and a SOFT challenge never takes evidence.
        """
        ...

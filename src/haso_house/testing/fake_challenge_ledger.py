"""A small, honest challenge ledger, and a scripted witness source.

`FakeChallengeLedger` keeps the promises of the `ChallengeLedger` and `EvidenceInbox` ports (one
pending challenge per client, the deadline as the only authority, single use, a WITNESS challenge
closes only on evidence it accepted itself) with none of the production ledger's telemetry. It
exists so that the use cases can be tested before `haso_house.challenges` is. The tests of the
real `ChallengeBook` remain the authority on the fine print.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from haso_house.domain.challenges import (
    DEFAULT_CHALLENGE_TTL_S,
    MAX_CHALLENGE_ROUNDS,
    Challenge,
    ChallengeBinding,
    ConfirmationKind,
    ConfirmedChallenge,
)
from haso_house.domain.clients import Client
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import Evidence, EvidenceKind, SoftConfirmation
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.challenges import (
    ChallengeExpiredError,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
)
from haso_house.ports.clock import Clock
from haso_house.ports.ids import IdSource


class FakeChallengeLedger:
    """The test double for `ChallengeLedger` and `EvidenceInbox`.

    Attributes:
        pending: The open challenges, by id.
        waits: The `timeout_s` of every `wait_for_evidence` call, in order.
    """

    def __init__(
        self,
        clock: Clock,
        ids: IdSource,
        *,
        ttl_s: float = DEFAULT_CHALLENGE_TTL_S,
        max_rounds: int = MAX_CHALLENGE_ROUNDS,
    ) -> None:
        self._clock = clock
        self._ids = ids
        self._ttl = timedelta(seconds=ttl_s)
        self._max_rounds = max_rounds
        self._rounds: dict[ChallengeId, int] = {}
        self._evidence: dict[ChallengeId, Evidence] = {}
        self.pending: dict[ChallengeId, Challenge] = {}
        self.waits: list[float] = []

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Open a challenge; the client's previous one, if any, is superseded."""
        for stale in [c for c in self.pending.values() if c.binding.client_id == binding.client_id]:
            self.cancel(stale.challenge_id)
        now = self._clock.now()
        challenge_id = ChallengeId(self._ids.new_id())
        challenge = Challenge(challenge_id, binding, now, now + self._ttl, prompt)
        self.pending[challenge_id] = challenge
        self._rounds[challenge_id] = 0
        return challenge

    def retry(
        self, challenge_id: ChallengeId, client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
    ) -> Challenge:
        """Validate a retry against the binding and count the round."""
        challenge = self._live(challenge_id)
        binding = challenge.binding
        if (binding.client_id, binding.tool, binding.args_digest) != (client_id, tool, digest):
            raise ChallengeMismatchError("the retry does not fit the challenge")
        self._rounds[challenge_id] += 1
        if self._rounds[challenge_id] > self._max_rounds:
            self.cancel(challenge_id)
            raise ChallengeRoundsExceededError("too many retries")
        return challenge

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        """Sleep on the clock until the time limit or the deadline, then say what is there.

        Simpler than the real ledger: evidence offered DURING the wait is only seen at its end.
        """
        self.waits.append(timeout_s)
        challenge = self.pending.get(challenge_id)
        if challenge is None or challenge_id in self._evidence:
            return challenge is not None
        left = (challenge.deadline - self._clock.now()).total_seconds()
        await self._clock.sleep(min(timeout_s, max(0.0, left)))
        return challenge_id in self._evidence and challenge_id in self.pending

    def offer(self, evidence: Evidence) -> bool:
        """Accept evidence for the client's pending WITNESS challenge, inside its window only."""
        for challenge in self.pending.values():
            binding = challenge.binding
            if (
                binding.client_id == evidence.client_id
                and binding.kind is ConfirmationKind.WITNESS
                and challenge.minted_at < evidence.observed_at < challenge.deadline
            ):
                self._evidence[challenge.challenge_id] = evidence
                return True
        return False

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        """Close the challenge for good and hand back its proof."""
        challenge = self._live(challenge_id)
        evidence = self._evidence.get(challenge_id)
        if challenge.binding.kind is ConfirmationKind.WITNESS and evidence is None:
            raise ChallengeMismatchError("a WITNESS challenge closes on evidence only")
        rounds = self._rounds[challenge_id]
        self.cancel(challenge_id)
        proof = evidence or SoftConfirmation(challenge_id, self._clock.now())
        return ConfirmedChallenge(challenge, proof, rounds)

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Forget a challenge; unknown ids are ignored."""
        self.pending.pop(challenge_id, None)
        self._rounds.pop(challenge_id, None)
        self._evidence.pop(challenge_id, None)

    def _live(self, challenge_id: ChallengeId) -> Challenge:
        challenge = self.pending.get(challenge_id)
        if challenge is None:
            raise ChallengeUnknownError("no such pending challenge")
        if challenge.is_expired(self._clock.now()):
            self.cancel(challenge_id)
            raise ChallengeExpiredError("the deadline has passed")
        return challenge


class ScriptedWitnessSource:
    """A `WitnessSource` that answers from a queue, for tests of the witness watcher.

    Attributes:
        verdicts: What `examine` answers, first in, first out; None when the queue is empty.
        examined: Every event it was shown, in order.
    """

    def __init__(self, *verdicts: Evidence | None) -> None:
        self.verdicts: list[Evidence | None] = list(verdicts)
        self.examined: list[StateChanged] = []

    @property
    def kind(self) -> EvidenceKind:
        """The one kind of evidence v0.1 knows."""
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        """Remember the event and answer with the next scripted verdict."""
        del clients, snapshot
        self.examined.append(event)
        return self.verdicts.pop(0) if self.verdicts else None

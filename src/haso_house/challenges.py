"""The challenge book: pending confirmations, their deadlines, and the only source of a proof.

Use cases see `ChallengeBook` as a `ChallengeLedger`; the witness watcher sees the same object
as an `EvidenceInbox` and can do nothing but offer. Four promises make a confirmation worth
something: the book is an ALLOW-list (an id it does not hold is refused, whatever the client
presents); its own clock decides expiry, and no step of the wall clock can stretch a deadline;
a challenge is single use; and the book is the only source of a proof (`consume` takes none and
hands back the evidence the book itself accepted).

It is in-process state on one event loop, so each synchronous method is atomic.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Final

from haso_house.clock import wait_at_most
from haso_house.domain.challenges import (
    DEFAULT_CHALLENGE_TTL_S,
    MAX_CHALLENGE_ROUNDS,
    MAX_CHALLENGE_TTL_S,
    Challenge,
    ChallengeBinding,
    ConfirmationKind,
    ConfirmedChallenge,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.evidence import ConfirmationProof, Evidence, SoftConfirmation
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.ports import challenges as ledger
from haso_house.ports.clock import Clock
from haso_house.ports.ids import IdSource
from haso_house.ports.telemetry import Telemetry, TelemetryValue
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_labels import ChallengeEvent, EvidenceVerdict, WaitOutcome
from haso_house.ports.telemetry_metrics import MetricName

EVIDENCE_CLOCK_TOLERANCE_S: Final = 1.0
"""How far ahead of the book's clock Home Assistant may date a press before it is refused."""

_REASONS: Final[Mapping[type[ledger.ChallengeError], ReasonCode]] = {
    ledger.ChallengeUnknownError: ReasonCode.CHALLENGE_UNKNOWN,
    ledger.ChallengeExpiredError: ReasonCode.CHALLENGE_EXPIRED,
    ledger.ChallengeMismatchError: ReasonCode.CHALLENGE_MISMATCH,
    ledger.ChallengeRoundsExceededError: ReasonCode.CHALLENGE_ROUNDS_EXCEEDED,
}
"""The refusal reason each ledger error is logged under."""


@dataclass(slots=True)
class _Pending:
    """One challenge the book holds and what it has learned about it since the mint.

    `changed` is set when evidence is accepted and when the challenge leaves the book (what a
    long-poll wakes up for); `expiry_logged` the first time the book sees it past its deadline.
    """

    challenge: Challenge
    minted_monotonic: float
    rounds: int = 0
    evidence: Evidence | None = None
    expiry_logged: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def kind(self) -> ConfirmationKind:
        """Which confirmation the challenge is waiting for."""
        return self.challenge.binding.kind


class _OperatorLog:
    """A log line and a counter per step: kinds, counts and reason codes, never an id or prompt."""

    def __init__(self, telemetry: Telemetry) -> None:
        self._telemetry = telemetry

    def step(self, event: ChallengeEvent, kind: ConfirmationKind, **fields: TelemetryValue) -> None:
        """Record a step in a challenge's life: the log line `challenge.<step>` and its counter."""
        self._telemetry.event(LogEvent(f"challenge.{event.value}"), kind=kind, **fields)
        self._telemetry.count(MetricName.CHALLENGES, kind=kind, event=event)

    def refusal[E: ledger.ChallengeError](self, error: E, kind: ConfirmationKind | None) -> E:
        """Record a refusal and hand `error` back to be raised; `kind` is None for an unknown id."""
        self._telemetry.event(LogEvent.CHALLENGE_REFUSED, reason=_REASONS[type(error)])
        self._telemetry.count(MetricName.CHALLENGES, kind=kind, event=ChallengeEvent.REFUSED)
        return error

    def verdict(self, evidence: Evidence, verdict: EvidenceVerdict) -> None:
        """Record what became of offered evidence."""
        if verdict is EvidenceVerdict.ACCEPTED:
            self._telemetry.event(LogEvent.WITNESS_EVIDENCE_ACCEPTED, evidence_kind=evidence.kind)
        else:
            rejected = LogEvent.WITNESS_EVIDENCE_REJECTED
            self._telemetry.event(rejected, evidence_kind=evidence.kind, verdict=verdict)
        self._telemetry.count(MetricName.WITNESS_EVIDENCE, verdict=verdict)


class ChallengeBook:
    """Pending confirmations: at most one per client, each with an absolute deadline.

    Every call first logs, once, what has reached its deadline since the last one. An expired
    challenge can do nothing any more, but stays until its client retries, mints again or
    cancels (at most one per client), so that a late retry is told "expired", not "unknown".

    Raises:
        InvalidValueError: `ttl_s` is not positive or exceeds `MAX_CHALLENGE_TTL_S`, or
            `max_rounds` is not within 1..`MAX_CHALLENGE_ROUNDS`.
    """

    def __init__(
        self,
        clock: Clock,
        ids: IdSource,
        telemetry: Telemetry,
        *,
        ttl_s: float = DEFAULT_CHALLENGE_TTL_S,
        max_rounds: int = MAX_CHALLENGE_ROUNDS,
    ) -> None:
        if not (0 < ttl_s <= MAX_CHALLENGE_TTL_S and 1 <= max_rounds <= MAX_CHALLENGE_ROUNDS):
            raise InvalidValueError(f"out of range: ttl_s={ttl_s}, max_rounds={max_rounds}")
        self._clock = clock
        self._ids = ids
        self._telemetry = telemetry
        self._log = _OperatorLog(telemetry)
        self._ttl_s = ttl_s
        self._max_rounds = max_rounds
        self._pending: dict[ChallengeId, _Pending] = {}

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Open a challenge for `binding`; the newest request of a client wins over its last."""
        self._note_expiries()
        for entry in self._of_client(binding.client_id):
            self._drop(entry, ChallengeEvent.SUPERSEDED)
        now = self._clock.now()
        challenge_id = ChallengeId(self._ids.new_id())
        deadline = now + timedelta(seconds=self._ttl_s)
        challenge = Challenge(challenge_id, binding, now, deadline, prompt)
        self._pending[challenge_id] = _Pending(challenge, self._clock.monotonic())
        targets = len(binding.entity_ids)
        self._log.step(ChallengeEvent.MINTED, binding.kind, entity_count=targets, ttl_s=self._ttl_s)
        return challenge

    def retry(
        self, challenge_id: ChallengeId, client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
    ) -> Challenge:
        """Return the pending challenge a retry refers to, and count the round.

        Raises:
            ChallengeUnknownError: The book holds no such challenge.
            ChallengeExpiredError: Its deadline has passed (it is dropped).
            ChallengeMismatchError: Another client, tool or digest. It costs the owner nothing.
            ChallengeRoundsExceededError: Too many retries (it is dropped).
        """
        entry = self._live(challenge_id)
        binding = entry.challenge.binding
        if (binding.client_id, binding.tool, binding.args_digest) != (client_id, tool, digest):
            error = ledger.ChallengeMismatchError("the retry does not fit the challenge")
            raise self._log.refusal(error, entry.kind)
        entry.rounds += 1
        if entry.rounds > self._max_rounds:
            self._drop(entry)
            error = ledger.ChallengeRoundsExceededError("too many retries")
            raise self._log.refusal(error, entry.kind)
        return entry.challenge

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        """Wait up to `timeout_s`, and never past the deadline, for evidence to be accepted."""
        started = self._clock.monotonic()
        entry = self._pending.get(challenge_id)
        kind = entry.kind if entry is not None else None
        with self._telemetry.span(SpanName.CHALLENGE_WAIT, kind=kind) as span:
            outcome = self._wait_outcome(challenge_id)
            if entry is not None and outcome is None:
                patience = min(timeout_s, self._seconds_left(entry))
                with contextlib.suppress(TimeoutError):
                    await wait_at_most(self._clock, entry.changed.wait(), patience)
                outcome = self._wait_outcome(challenge_id)
            outcome = outcome or WaitOutcome.TIMEOUT
            span.set(outcome=outcome)
        self._note_expiries()  # a wait that ran into the deadline is where an expiry shows first
        waited_s = self._clock.monotonic() - started
        self._telemetry.observe(MetricName.CHALLENGE_WAIT, waited_s, kind=kind, outcome=outcome)
        return outcome is WaitOutcome.EVIDENCE

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        """Close the challenge for good and return it with the proof the book itself holds.

        Raises:
            ChallengeUnknownError: Not pending (already consumed, cancelled, superseded).
            ChallengeExpiredError: The deadline has passed (it is dropped).
            ChallengeMismatchError: A WITNESS challenge that holds no evidence (it stays open).
        """
        entry = self._live(challenge_id)
        proof = self._proof_of(entry)
        self._drop(entry)
        waited = (self._clock.monotonic() - entry.minted_monotonic) * 1000.0
        self._log.step(ChallengeEvent.CONSUMED, entry.kind, rounds=entry.rounds, waited_ms=waited)
        return ConfirmedChallenge(entry.challenge, proof, entry.rounds)

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Drop a challenge: the person declined, or the client was revoked. Unknown ids pass."""
        self._note_expiries()
        entry = self._pending.get(challenge_id)
        if entry is not None:
            self._drop(entry, ChallengeEvent.DECLINED)

    def offer(self, evidence: Evidence) -> bool:
        """Hand in evidence. Returns whether a pending challenge accepted it.

        Every offer gets one verdict, logged and counted here: `accepted`, `outside_window` or
        `no_pending_challenge`. A later press inside the window replaces an earlier one.
        """
        self._note_expiries()
        verdict = self._verdict_on(evidence)
        self._log.verdict(evidence, verdict)
        return verdict is EvidenceVerdict.ACCEPTED

    def _verdict_on(self, evidence: Evidence) -> EvidenceVerdict:
        mine = self._of_client(evidence.client_id)
        entry = next((e for e in mine if e.kind is ConfirmationKind.WITNESS), None)
        if entry is None:
            return EvidenceVerdict.NO_PENDING_CHALLENGE
        # The window opens after the mint, closes at the deadline and is never in the future: a
        # Home Assistant clock that runs ahead makes a press BEFORE the request look like one after.
        not_yet = self._clock.now() + timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)
        closes = min(entry.challenge.deadline, not_yet)
        in_window = entry.challenge.minted_at < evidence.observed_at < closes
        if not in_window or self._expired(entry):
            return EvidenceVerdict.OUTSIDE_WINDOW
        entry.evidence = evidence
        entry.changed.set()
        return EvidenceVerdict.ACCEPTED

    def _proof_of(self, entry: _Pending) -> ConfirmationProof:
        # Only SOFT closes without evidence; any other kind, even one added later, fails closed.
        if entry.kind is ConfirmationKind.SOFT:
            return SoftConfirmation(entry.challenge.challenge_id, self._clock.now())
        if entry.evidence is None:
            error = ledger.ChallengeMismatchError("it closes on witnessed evidence only")
            raise self._log.refusal(error, entry.kind)
        return entry.evidence

    def _wait_outcome(self, challenge_id: ChallengeId) -> WaitOutcome | None:
        """How a long-poll stands right now; None while it is still worth waiting."""
        entry = self._pending.get(challenge_id)
        if entry is None:
            return WaitOutcome.GONE
        if self._expired(entry):
            return WaitOutcome.TIMEOUT
        return WaitOutcome.EVIDENCE if entry.evidence is not None else None

    def _live(self, challenge_id: ChallengeId) -> _Pending:
        self._note_expiries()
        entry = self._pending.get(challenge_id)
        if entry is None:
            raise self._log.refusal(ledger.ChallengeUnknownError("no such pending challenge"), None)
        if self._expired(entry):
            self._drop(entry)
            error = ledger.ChallengeExpiredError("the deadline has passed")
            raise self._log.refusal(error, entry.kind)
        return entry

    def _seconds_left(self, entry: _Pending) -> float:
        """What is left until the deadline, or of `ttl_s` of monotonic time if that is less.

        A host with no real-time clock gets its wall clock stepped. A step forwards ends a
        challenge early, which fails closed; the monotonic bound stops a step back extending one.
        """
        by_deadline = (entry.challenge.deadline - self._clock.now()).total_seconds()
        by_age = self._ttl_s - (self._clock.monotonic() - entry.minted_monotonic)
        return min(by_deadline, by_age)

    def _expired(self, entry: _Pending) -> bool:
        return self._seconds_left(entry) <= 0

    def _of_client(self, client_id: ClientId) -> list[_Pending]:
        return [e for e in self._pending.values() if e.challenge.binding.client_id == client_id]

    def _note_expiries(self) -> None:
        """Log, once each, the challenges that reached their deadline since the book last looked."""
        for entry in self._pending.values():
            if self._expired(entry) and not entry.expiry_logged:
                entry.expiry_logged = True
                self._log.step(ChallengeEvent.EXPIRED, entry.kind, rounds=entry.rounds)

    def _drop(self, entry: _Pending, step: ChallengeEvent | None = None) -> None:
        """Take `entry` out of the book, waking its long-poll; log `step` unless it had expired."""
        del self._pending[entry.challenge.challenge_id]
        entry.changed.set()
        if step is not None and not entry.expiry_logged:
            self._log.step(step, entry.kind)

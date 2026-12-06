"""The challenge book: pending confirmations, their deadlines, and the only source of a proof.

`ChallengeBook` is the `ChallengeLedger` of the use cases and the `EvidenceInbox` of the witness
watcher. It is in-process state on one event loop, so each synchronous method is atomic.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from haso_house.domain import (
    DEFAULT_CHALLENGE_TTL_S,
    EVIDENCE_CLOCK_TOLERANCE_S,
    MAX_CHALLENGE_ROUNDS,
    MAX_CHALLENGE_TTL_S,
    ArgsDigest,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    ConfirmationProof,
    ConfirmedChallenge,
    DebouncedPress,
    EntryPoint,
    Evidence,
    InvalidValueError,
    SoftConfirmation,
)
from haso_house.ports import (
    ChallengeBusyError,
    ChallengeError,
    ChallengeEvent,
    ChallengeExpiredError,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    Clock,
    EvidenceVerdict,
    IdSource,
    LogEvent,
    MetricName,
    SpanName,
    Telemetry,
    TelemetryValue,
    WaitOutcome,
    wait_at_most,
)


@dataclass(slots=True)
class _Pending:
    """One challenge the book holds and what it has learned about it since the mint.

    `changed` wakes a long-poll: it is set when evidence is accepted, when a press came too soon
    and when the entry is dropped. "Press once more." is owed after such a press, and said once.
    """

    challenge: Challenge
    minted_monotonic: float
    rounds: int = 0
    evidence: Evidence | None = None
    press_again_owed: bool = False
    press_again_said: bool = False
    expiry_logged: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def kind(self) -> ConfirmationKind:
        """Which confirmation the challenge is waiting for."""
        return self.challenge.binding.kind


class ChallengeBook:
    """Pending confirmations: at most one per client, each with an absolute deadline.

    An expired challenge stays until its client retries, mints again or cancels, so that a late
    retry is told "expired", not "unknown".

    Raises:
        InvalidValueError: `ttl_s` is not positive or exceeds `MAX_CHALLENGE_TTL_S`.
    """

    def __init__(
        self,
        clock: Clock,
        ids: IdSource,
        telemetry: Telemetry,
        *,
        ttl_s: float = DEFAULT_CHALLENGE_TTL_S,
    ) -> None:
        if not 0 < ttl_s <= MAX_CHALLENGE_TTL_S:
            raise InvalidValueError(f"out of range: ttl_s={ttl_s}")
        self._clock = clock
        self._ids = ids
        self._telemetry = telemetry
        self._ttl_s = ttl_s
        self._pending: dict[ChallengeId, _Pending] = {}

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Open a challenge for `binding`; the newest request of a client wins over its last.

        Except over a live WITNESS challenge of another session (or of none): a person may be
        walking to the button for THAT question, so it stays, and this one is refused.

        Raises:
            ChallengeBusyError: Such a WITNESS challenge is open. Nothing changes.
        """
        self._note_expiries()
        earlier = self._of_client(binding.client_id)
        if any(self._held_against(entry, binding) for entry in earlier):
            raise self._refusal(ChallengeBusyError("a witness challenge is open"), binding.kind)
        for entry in earlier:
            self._drop(entry, ChallengeEvent.SUPERSEDED)
        now = self._clock.now()
        challenge_id = ChallengeId(self._ids.new_id())
        deadline = now + timedelta(seconds=self._ttl_s)
        challenge = Challenge(challenge_id, binding, now, deadline, prompt)
        self._pending[challenge_id] = _Pending(challenge, self._clock.monotonic())
        targets = len(binding.entity_ids)
        # The id exists only now, so no caller could have bound it around this line.
        with self._telemetry.bound(challenge_id=challenge_id):
            self._step(ChallengeEvent.MINTED, binding.kind, entity_count=targets, ttl_s=self._ttl_s)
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
            error = ChallengeMismatchError("the retry does not fit the challenge")
            raise self._refusal(error, entry.kind)
        entry.rounds += 1
        if entry.rounds > MAX_CHALLENGE_ROUNDS:
            self._drop(entry)
            error = ChallengeRoundsExceededError("too many retries")
            raise self._refusal(error, entry.kind)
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
                entry.changed.clear()  # an earlier round may have been woken to say "press again"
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
        self._step(ChallengeEvent.CONSUMED, entry.kind, rounds=entry.rounds, waited_ms=waited)
        return ConfirmedChallenge(entry.challenge, proof, entry.rounds)

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Drop a challenge: the person declined, or the client was revoked. Unknown ids pass."""
        self._note_expiries()
        entry = self._pending.get(challenge_id)
        if entry is not None:
            self._drop(entry, ChallengeEvent.DECLINED)

    def offer(self, evidence: Evidence) -> bool:
        """Hand in evidence. Returns whether a pending challenge accepted it.

        A later press inside the window replaces an earlier one.
        """
        self._note_expiries()
        verdict, entry = self._verdict_on(evidence)
        # The watcher knows whose press it was, never which challenge it answers: the book does.
        challenge = {} if entry is None else {"challenge_id": entry.challenge.challenge_id}
        with self._telemetry.bound(**challenge):
            self._report_verdict(evidence, verdict)
        return verdict is EvidenceVerdict.ACCEPTED

    def debounced(self, press: DebouncedPress) -> None:
        """Note a press that ONLY the debounce rejected. It confirms nothing.

        Its witness has counted it already, so the book reports no verdict of its own.

        The challenge it was meant for stays open and unchanged: its held round ends early, and
        says "Press once more." (`take_press_again`), once in the life of the challenge.
        """
        self._note_expiries()
        entry = self._witness_challenge_of(press.client_id)
        if entry is None or entry.evidence is not None or entry.press_again_said:
            return  # nobody is waiting, a press already counted, or it has been said
        if self._in_window(entry, press.observed_at):
            entry.press_again_owed = True
            entry.changed.set()

    def take_press_again(self, challenge_id: ChallengeId) -> bool:
        """Whether the round that ends now says "Press once more.". True ONCE per challenge."""
        entry = self._pending.get(challenge_id)
        if entry is None or not entry.press_again_owed:
            return False
        entry.press_again_owed, entry.press_again_said = False, True
        return True

    def _verdict_on(self, evidence: Evidence) -> tuple[EvidenceVerdict, _Pending | None]:
        """The verdict on a press, and the pending WITNESS challenge it was judged against."""
        entry = self._witness_challenge_of(evidence.client_id)
        if entry is None:
            return EvidenceVerdict.NO_PENDING_CHALLENGE, None
        if not self._in_window(entry, evidence.observed_at):
            return EvidenceVerdict.OUTSIDE_WINDOW, entry
        entry.evidence = evidence
        entry.changed.set()
        return EvidenceVerdict.ACCEPTED, entry

    def _witness_challenge_of(self, client_id: ClientId) -> _Pending | None:
        mine = self._of_client(client_id)
        return next((e for e in mine if e.kind is ConfirmationKind.WITNESS), None)

    def _in_window(self, entry: _Pending, observed_at: datetime) -> bool:
        """Whether a press counts for `entry`: after its mint, before its deadline, not yet to come.

        A Home Assistant clock that runs ahead makes a press BEFORE the request look like one after.
        """
        not_yet = self._clock.now() + timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)
        closes = min(entry.challenge.deadline, not_yet)
        return entry.challenge.minted_at < observed_at < closes and not self._expired(entry)

    def _proof_of(self, entry: _Pending) -> ConfirmationProof:
        # Only SOFT closes without evidence; any other kind, even one added later, fails closed.
        if entry.kind is ConfirmationKind.SOFT:
            return SoftConfirmation(entry.challenge.challenge_id, self._clock.now())
        if entry.evidence is None:
            error = ChallengeMismatchError("it closes on witnessed evidence only")
            raise self._refusal(error, entry.kind)
        return entry.evidence

    def _wait_outcome(self, challenge_id: ChallengeId) -> WaitOutcome | None:
        """How a long-poll stands right now; None while it is still worth waiting."""
        entry = self._pending.get(challenge_id)
        if entry is None:
            return WaitOutcome.GONE
        if self._expired(entry):
            return WaitOutcome.TIMEOUT
        if entry.evidence is not None:
            return WaitOutcome.EVIDENCE
        return WaitOutcome.PRESS_AGAIN if entry.press_again_owed else None

    def _live(self, challenge_id: ChallengeId) -> _Pending:
        self._note_expiries()
        entry = self._pending.get(challenge_id)
        if entry is None:
            raise self._refusal(ChallengeUnknownError("no such pending challenge"), None)
        if self._expired(entry):
            self._drop(entry)
            error = ChallengeExpiredError("the deadline has passed")
            raise self._refusal(error, entry.kind)
        return entry

    def _seconds_left(self, entry: _Pending) -> float:
        """What is left until the deadline, or of `ttl_s` of monotonic time if that is less.

        The monotonic bound stops a wall clock that is stepped back from extending a challenge.
        """
        by_deadline = (entry.challenge.deadline - self._clock.now()).total_seconds()
        by_age = self._ttl_s - (self._clock.monotonic() - entry.minted_monotonic)
        return min(by_deadline, by_age)

    def _held_against(self, entry: _Pending, binding: ChallengeBinding) -> bool:
        """Whether `entry` is a live WITNESS challenge that `binding`'s request may not replace."""
        if entry.kind is not ConfirmationKind.WITNESS or self._expired(entry):
            return False
        asked_in = entry.challenge.binding.session_id
        return asked_in is None or asked_in != binding.session_id

    def _expired(self, entry: _Pending) -> bool:
        return self._seconds_left(entry) <= 0

    def _of_client(self, client_id: ClientId) -> list[_Pending]:
        return [e for e in self._pending.values() if e.challenge.binding.client_id == client_id]

    def _note_expiries(self) -> None:
        """Log, once each, the challenges that reached their deadline since the book last looked."""
        for entry in self._pending.values():
            if self._expired(entry) and not entry.expiry_logged:
                entry.expiry_logged = True
                # Whoever calls next finds it: the line must not borrow that caller's identifiers.
                contextvars.Context().run(self._log_expiry, entry)

    def _log_expiry(self, entry: _Pending) -> None:
        with self._telemetry.bound(challenge_id=entry.challenge.challenge_id):
            self._step(ChallengeEvent.EXPIRED, entry.kind, rounds=entry.rounds)

    def _drop(self, entry: _Pending, step: ChallengeEvent | None = None) -> None:
        """Take `entry` out of the book, waking its long-poll; log `step` unless it had expired."""
        del self._pending[entry.challenge.challenge_id]
        entry.changed.set()
        if step is not None and not entry.expiry_logged:
            self._step(step, entry.kind)

    # Telemetry: kinds, counts and reason codes, never an id or the prompt.

    def _step(
        self, event: ChallengeEvent, kind: ConfirmationKind, **fields: TelemetryValue
    ) -> None:
        """Record a step in a challenge's life: the log line `challenge.<step>` and its counter."""
        self._telemetry.event(LogEvent(f"challenge.{event.value}"), kind=kind, **fields)
        self._telemetry.count(MetricName.CHALLENGES, kind=kind, event=event)

    def _refusal[E: ChallengeError](self, error: E, kind: ConfirmationKind | None) -> E:
        """Record a refusal and hand `error` back to be raised; `kind` is None for an unknown id."""
        self._telemetry.event(LogEvent.CHALLENGE_REFUSED, reason=error.reason)
        self._telemetry.count(MetricName.CHALLENGES, kind=kind, event=ChallengeEvent.REFUSED)
        return error

    def _report_verdict(self, evidence: Evidence, verdict: EvidenceVerdict) -> None:
        """Record what became of offered evidence."""
        if verdict is EvidenceVerdict.ACCEPTED:
            self._telemetry.event(LogEvent.WITNESS_EVIDENCE_ACCEPTED, evidence_kind=evidence.kind)
        else:
            rejected = LogEvent.WITNESS_EVIDENCE_REJECTED
            self._telemetry.event(rejected, evidence_kind=evidence.kind, verdict=verdict)
        self._telemetry.count(MetricName.WITNESS_EVIDENCE, verdict=verdict)

"""The actuation path, in the one fixed order every actuating tool follows. Ports only.

A FIRST call is admitted, has its taint observed, takes ONE snapshot, proposes, is evaluated, has
the decision audited BEFORE anything runs, and then executes, opens a challenge or refuses. A
RETRY validates its challenge (and pays for the call after all when the ledger refuses it),
long-polls for a witness, looks the client up again, consumes the challenge, and only then decides
again: on a NEW snapshot, with the proof the ledger handed out. Any difference from what the
challenge was bound to cancels the action. Every call is concluded exactly once.

Top to bottom: the ORDER of both rounds (`ActuationPipeline`, `_Call`), the WORDING of answers
(from `nothing_there` on), and the DECISION record.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from haso_house.clock import wait_at_most
from haso_house.domain.approved import ActuationRef
from haso_house.domain.audit import AuditEvent, AuditKind, AuditRecord
from haso_house.domain.challenges import (
    LONG_POLL_S,
    ChallengeBinding,
    ConfirmationKind,
    ConfirmedChallenge,
)
from haso_house.domain.confirmation import (
    ConfirmationRound,
    PendingConfirmation,
    SoftAnswer,
    ToolOutcome,
)
from haso_house.domain.context import CallContext
from haso_house.domain.decisions import (
    Approved,
    Decision,
    DecisionOutcome,
    EntityAction,
    NeedsConfirmation,
    ProposedAction,
    ProposedWork,
    Refused,
    outcome_of,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.evidence import ConfirmationProof, Evidence
from haso_house.domain.execution import ExecutionReport
from haso_house.domain.ids import ChallengeId, DecisionId
from haso_house.domain.json_types import EMPTY_OBJECT, JsonObject, JsonValue
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.tiers import WITNESS_MAX_ENTITIES
from haso_house.ports import actuation_path
from haso_house.ports import challenges as ledger
from haso_house.ports.admission import CallGuard
from haso_house.ports.client_state import ClientDirectory, RateLimiter, TaintLedger
from haso_house.ports.clock import Clock
from haso_house.ports.ha_link import HouseError
from haso_house.ports.ids import IdSource
from haso_house.ports.stores import AuditSink, AuditWriteError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName

AUDIT_WAIT_S = 2.0
"""Longest wait for one audit write; a trail that does not answer counts as one that failed."""

_LEDGER_REFUSALS: dict[type[ledger.ChallengeError], ReasonCode] = {
    ledger.ChallengeExpiredError: ReasonCode.CHALLENGE_EXPIRED,
    ledger.ChallengeMismatchError: ReasonCode.CHALLENGE_MISMATCH,
    ledger.ChallengeRoundsExceededError: ReasonCode.CHALLENGE_ROUNDS_EXCEEDED,
}
"""The refusal each ledger error is answered with. Anything else is `challenge_unknown`."""


@dataclass(frozen=True, slots=True)
class Proposed:
    """A request resolved on one snapshot: the work, and what only its proposer can say of it.

    Who asks, and in how tainted a session, is NOT a proposer's to say: the path adds that
    itself, from the admitted call and from what the taint ledger answered.

    Attributes:
        work: What would be done, on RESOLVED entities; or the routine to run.
        detail: Keys the `detail` of a run gains (`routine`, `intent`).
        say: What a voice client says after a COMPLETE success. None stays silent.
    """

    work: ProposedWork
    detail: JsonObject = field(default=EMPTY_OBJECT)
    say: str | None = None


type Propose = Callable[[HouseSnapshot], Awaitable[Proposed | ToolEnvelope]]
"""Resolves a request on the snapshot it is given, or answers why there is nothing to propose."""


@dataclass(frozen=True, slots=True)
class ActuationDeps:
    """Every port the actuation path is composed of, handed over by the composition root.

    `policy` is the only source of an approval, `challenges` the only source of a proof, and
    `clients` is asked again after a wait, because a reload may have revoked the caller.
    """

    guard: CallGuard
    taint: TaintLedger
    clients: ClientDirectory
    house: actuation_path.HouseView
    policy: actuation_path.PolicyDecider
    runner: actuation_path.ActionRunner
    challenges: ledger.ChallengeLedger
    limiter: RateLimiter
    audit: AuditSink
    clock: Clock
    ids: IdSource
    telemetry: Telemetry


class ActuationPipeline:
    """Admits a call, carries it along the actuation path, and concludes it exactly once."""

    def __init__(self, deps: ActuationDeps) -> None:
        self._deps = deps

    async def decide_and_act(
        self,
        ctx: CallContext,
        ref: ActuationRef,
        propose: Propose,
        confirmation: ConfirmationRound,
        *,
        text: str | None = None,
    ) -> ToolOutcome:
        """Admit, decide and, if allowed, act. Never raises for an expected condition.

        `propose` resolves the request on the snapshot it is given, and is asked again on a NEW
        snapshot once a challenge was consumed. `ref` ties an approval to this call, and its
        argument digest binds a challenge. `text` is what the person said, when the tool carries
        it: it goes to the call guard, for the call's audit record, and nowhere else.
        """
        deps = self._deps
        started = deps.clock.monotonic()
        refusal = deps.guard.admit(ctx, charge=not confirmation.is_retry)
        if refusal is not None:
            return await deps.guard.conclude(ctx, refusal, started, text=text)
        # From here on "tainted" is what the LEDGER answered. The client's claim only feeds it.
        tainted = deps.taint.observe(ctx.client.client_id, ctx.claims)
        outcome = await _Call(deps, ctx, ref, propose, tainted, confirmation).answer()
        envelope = outcome.envelope if isinstance(outcome, PendingConfirmation) else outcome
        await deps.guard.conclude(ctx, envelope, started, tainted=tainted, text=text)
        return outcome


@dataclass(frozen=True, slots=True)
class _Call:
    """One admitted call on its way along the path, with everything that stays the same for it."""

    deps: ActuationDeps
    ctx: CallContext
    ref: ActuationRef
    propose: Propose
    tainted: bool
    confirmation: ConfirmationRound

    async def answer(self) -> ToolOutcome:
        """Run a first round or a retry round. House and ledger errors become envelopes."""
        challenge_id = self.confirmation.challenge_id
        try:
            if challenge_id is None:
                return await self._decide()
            with self.deps.telemetry.bound(challenge_id=challenge_id):
                try:
                    return await self._retry(challenge_id)
                except ledger.ChallengeError as error:
                    return await self._refused(challenge_id, error)
        except actuation_path.HouseNotSyncedError:
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        except HouseError:
            return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)

    async def _decide(self, closed: ConfirmedChallenge | None = None) -> ToolOutcome:
        """Take ONE snapshot, propose on it, evaluate, record the decision, and only then act."""
        deps, ctx = self.deps, self.ctx
        snapshot = deps.house.snapshot()
        decision_id = DecisionId(deps.ids.new_id())
        proposal = await self.propose(snapshot)
        with deps.telemetry.bound(decision_id=decision_id):
            base = replace(
                self._base(AuditKind.DECISION),
                decision_id=decision_id,
                serial=deps.policy.serial,
                challenge_id=None if closed is None else closed.challenge.challenge_id,
                tainted=self.tainted,
                wake_word=ctx.claims.wake_word,
            )
            if isinstance(proposal, ToolEnvelope):
                return await self._nothing_proposed(proposal, base, confirmed=closed is not None)
            asked = ProposedAction(
                decision_id, ctx.client, ctx.tool, ctx.claims, self.tainted, proposal.work
            )
            proof = None if closed is None else closed.proof
            decision = deps.policy.evaluate(asked, self.ref, snapshot, proof)
            if not await self._record(_decision_record(base, proposal.work, decision)):
                # FAIL CLOSED: attribution lives only in the trail, so without it nothing runs.
                return ToolEnvelope.because(ReasonCode.AUDIT_UNAVAILABLE)
            if isinstance(decision, NeedsConfirmation) and closed is None:
                return await self._open_challenge(decision)
            return await self._carry_out(proposal, decision, closed)

    async def _nothing_proposed(
        self, answer: ToolEnvelope, base: AuditRecord, *, confirmed: bool
    ) -> ToolEnvelope:
        """There was nothing to put to policy. "Not there" must cost what "not yours" costs."""
        if answer.status is not EnvelopeStatus.MISS:
            return answer
        if self.ctx.tool is not EntryPoint.HANDLE_UTTERANCE:
            # "Not yours" writes a DECISION record and fails closed on it, so "not there" does
            # too: else a failing trail, or the time a write takes, would tell the two apart.
            # (Not on the fast path, where most sentences are no house command at all.)
            record = replace(base, outcome=DecisionOutcome.REFUSED, reason=ReasonCode.NO_MATCH)
            if not await self._record(record):
                return ToolEnvelope.because(ReasonCode.AUDIT_UNAVAILABLE)
        # Once confirmed, targets that no longer resolve are a change, not a fresh miss.
        return ToolEnvelope.because(ReasonCode.POLICY_CHANGED) if confirmed else answer

    async def _carry_out(
        self, proposed: Proposed, decision: Decision, closed: ConfirmedChallenge | None
    ) -> ToolEnvelope:
        if isinstance(decision, Refused):
            return _refusal(decision, self.ctx.tool, confirmed=closed is not None)
        if not isinstance(decision, Approved) or _differs(decision, closed):
            # Asked again WITH a proof, policy wants another one, or decided on something else.
            return ToolEnvelope.because(ReasonCode.POLICY_CHANGED)
        try:
            report = await self.deps.runner.execute(decision.action)
        except actuation_path.IdempotencyConflictError:
            return ToolEnvelope.because(ReasonCode.IDEMPOTENCY_CONFLICT)
        return _run_answer(report, proposed, decision)

    async def _open_challenge(self, decision: NeedsConfirmation) -> ToolOutcome:
        """Issue a challenge bound to this very request and decision. Nothing has run."""
        deps, ctx = self.deps, self.ctx
        if not self.confirmation.supported:
            return ToolEnvelope.because(ReasonCode.CONFIRMATION_UNSUPPORTED)
        if not deps.limiter.try_mint(ctx.client):
            return ToolEnvelope.because(ReasonCode.CHALLENGE_MINT_LIMITED)
        who, digest, ids = ctx.client.client_id, self.ref.args_digest, set(decision.entity_ids)
        binding = ChallengeBinding(
            who, ctx.tool, digest, decision.kind, tuple(sorted(ids)), decision.policy_hash
        )
        challenge = deps.challenges.issue(binding, decision.prompt)
        with deps.telemetry.bound(challenge_id=challenge.challenge_id):
            await self._record_challenge(challenge.challenge_id, AuditEvent.MINTED)
        return PendingConfirmation.of(challenge, deps.clock.now())

    async def _retry(self, challenge_id: ChallengeId) -> ToolOutcome:
        deps, ctx, answer = self.deps, self.ctx, self.confirmation.answer
        client_id = ctx.client.client_id
        challenge = deps.challenges.retry(challenge_id, client_id, ctx.tool, self.ref.args_digest)
        if answer is SoftAnswer.DECLINED:
            declined = ReasonCode.CONFIRMATION_DECLINED
            return await self._drop(challenge_id, declined, AuditEvent.DECLINED)
        if challenge.binding.kind is ConfirmationKind.SOFT:
            confirmed = answer is SoftAnswer.ACCEPTED
        else:  # only evidence the LEDGER holds closes a WITNESS challenge; a client's yes does not
            confirmed = await deps.challenges.wait_for_evidence(challenge_id, LONG_POLL_S)
        if not confirmed:
            return PendingConfirmation.of(challenge, deps.clock.now())
        # REVOCATION MID-WAIT: a key revoked while its owner walked to the button confirms nothing.
        current = deps.clients.get(client_id)
        if current is None or current.suspended:
            return await self._drop(challenge_id, ReasonCode.CLIENT_SUSPENDED)
        if current != ctx.client:
            # Its entry was EDITED during the wait (a reach narrowed, a pin moved). This call was
            # authenticated as a client that no longer exists in that form: it decides nothing.
            return await self._drop(challenge_id, ReasonCode.POLICY_CHANGED)
        closed = deps.challenges.consume(challenge_id)
        await self._record_challenge(challenge_id, AuditEvent.CONSUMED, proof=closed.proof)
        return await self._decide(closed)

    async def _drop(
        self, challenge_id: ChallengeId, reason: ReasonCode, event: AuditEvent = AuditEvent.REFUSED
    ) -> ToolEnvelope:
        """Cancel the challenge, put that on the trail, and answer why. Nothing has run."""
        self.deps.challenges.cancel(challenge_id)
        await self._record_challenge(challenge_id, event, reason)
        return ToolEnvelope.because(reason)

    async def _refused(self, challenge_id: ChallengeId, why: ledger.ChallengeError) -> ToolEnvelope:
        """The ledger refused: the call was no retry after all, so it pays like any other call."""
        charged = self.deps.guard.charge(self.ctx)
        if charged is not None:
            return charged
        reason = _LEDGER_REFUSALS.get(type(why), ReasonCode.CHALLENGE_UNKNOWN)
        await self._record_challenge(challenge_id, AuditEvent.REFUSED, reason)
        return ToolEnvelope.because(reason)

    async def _record_challenge(
        self,
        challenge_id: ChallengeId,
        event: AuditEvent,
        reason: ReasonCode | None = None,
        proof: ConfirmationProof | None = None,
    ) -> None:
        """Written after the fact: a record that is lost is reported, and the answer stands."""
        base = self._base(AuditKind.CHALLENGE)
        record = replace(base, event=event, reason=reason, challenge_id=challenge_id)
        if isinstance(proof, Evidence):
            record = replace(record, evidence_kind=proof.kind, evidence_entity=proof.entity_id)
        await self._record(record)

    def _base(self, kind: AuditKind) -> AuditRecord:
        """What every record of this call shares: when, who asked, and through which tool."""
        ctx = self.ctx
        return AuditRecord(
            at=self.deps.clock.now(),
            kind=kind,
            request_id=ctx.request_id,
            client_id=ctx.client.client_id,
            client_kind=ctx.client.kind,
            session_id=ctx.claims.session_id,
            tool=ctx.tool,
        )

    async def _record(self, record: AuditRecord) -> bool:
        """Write one audit record within a time limit. False means it is NOT on the trail."""
        deps = self.deps
        try:
            await wait_at_most(deps.clock, deps.audit.record(record), AUDIT_WAIT_S)
        except AuditWriteError:
            return False  # the sink has logged and counted its own failure
        except TimeoutError:
            # A sink that hangs has reported nothing, so this is the only trace of the lost record.
            deps.telemetry.event(
                LogEvent.AUDIT_WRITE_FAILED, kind=record.kind, error_type="TimeoutError"
            )
            deps.telemetry.count(MetricName.AUDIT_WRITE_FAILURES)
            return False
        return True


def nothing_there(tool: EntryPoint) -> ToolEnvelope:
    """The ONE answer to "nothing there", so that out of scope and absent cannot be told apart.

    `act` and `run_routine` speak it. On the fast path it is silent (the words go on to a model)
    and it answers EVERY miss: a planner knows no scopes, so its own reasons would tell a caller
    which names exist anywhere in the house. Why a sentence missed stays in its telemetry.
    """
    if tool is EntryPoint.HANDLE_UTTERANCE:
        return ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    return ToolEnvelope.because(ReasonCode.NO_MATCH)


def _refusal(decision: Refused, tool: EntryPoint, *, confirmed: bool) -> ToolEnvelope:
    if decision.reason is ReasonCode.OUT_OF_SCOPE:
        # Whoever confirmed held a challenge for these very targets: there is nothing to hide
        # from them any more, and "it changed while you waited" is the truth.
        return ToolEnvelope.because(ReasonCode.POLICY_CHANGED) if confirmed else nothing_there(tool)
    if decision.reason is ReasonCode.NEVER_TIER and decision.blocked:
        return ToolEnvelope.because(decision.reason, detail={"blocked": list(decision.blocked)})
    if decision.reason is ReasonCode.TOO_MANY_TARGETS:
        # The limit, never how many matched: that would count what the caller may not see.
        return ToolEnvelope.because(decision.reason, detail={"limit": WITNESS_MAX_ENTITIES})
    return ToolEnvelope.because(decision.reason)


def _differs(decision: Approved, closed: ConfirmedChallenge | None) -> bool:
    """Whether an approval is for other targets, or rests on another policy, than the challenge."""
    if closed is None:
        return False
    action, binding = decision.action, closed.challenge.binding
    return action.entity_ids != binding.entity_ids or action.policy_hash != binding.policy_hash


def _run_answer(report: ExecutionReport, proposed: Proposed, decision: Approved) -> ToolEnvelope:
    """What work that ran came to: `ok`, `partial` with what failed, or nothing responded."""
    if report.is_total_failure:
        return ToolEnvelope.because(ReasonCode.EXECUTION_FAILED)
    detail: dict[str, JsonValue] = {"replayed": report.replayed, **proposed.detail}
    if isinstance(proposed.work, EntityAction):  # a routine's script is not the caller's to know
        detail |= {"changed": list(report.executed_ids), "failed": list(report.failed_ids)}
    clamp = decision.adjustment
    if clamp is not None:
        clamped = {"clamp_id": clamp.clamp_id, "requested": clamp.requested}
        detail["clamped"] = {**clamped, "applied": clamp.applied}
    if report.is_complete:
        return ToolEnvelope.ok(say=proposed.say, detail=detail)
    return ToolEnvelope.because(ReasonCode.SOME_CALLS_FAILED, detail=detail)


def _decision_record(base: AuditRecord, work: ProposedWork, decision: Decision) -> AuditRecord:
    """The DECISION record. It keeps the TRUE reason, `out_of_scope` included."""
    proposed = sorted(e.entity_id for e in work.entities) if isinstance(work, EntityAction) else []
    record = replace(base, outcome=outcome_of(decision), entity_ids=tuple(proposed))
    if isinstance(decision, Refused):
        return replace(record, reason=decision.reason, tier=decision.tier)
    # An approval and a request for confirmation both name a tier, the targets and the policy.
    decided = decision.action if isinstance(decision, Approved) else decision
    calls = decision.action.calls if isinstance(decision, Approved) else ()
    return replace(
        record,
        tier=decided.tier,
        entity_ids=record.entity_ids or tuple(sorted(decided.entity_ids)),
        services=tuple(sorted({call.service.dotted for call in calls})),
        policy_hash=decided.policy_hash,
    )

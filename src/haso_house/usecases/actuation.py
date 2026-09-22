"""The actuation path: the one fixed order every actuating tool follows, first call and retry.

docs/ARCHITECTURE.md sections 5 and 6 give the order. A decision is audited BEFORE anything runs,
and every call is concluded exactly once. A dry run takes the same path and stops where a real
call would open a challenge or execute.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from haso_house.domain import (
    EMPTY_OBJECT,
    LONG_POLL_S,
    ActuationRef,
    Approved,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallContext,
    ChallengeBinding,
    ChallengeId,
    ConfirmationKind,
    ConfirmationProof,
    ConfirmationRound,
    ConfirmedChallenge,
    Decision,
    DecisionId,
    DecisionOutcome,
    EntityAction,
    EntityLimits,
    EntryPoint,
    EnvelopeStatus,
    Evidence,
    ExecutionReport,
    HouseSnapshot,
    JsonObject,
    JsonValue,
    NeedsConfirmation,
    PendingConfirmation,
    ProposedAction,
    ProposedWork,
    ReasonCode,
    Refused,
    SoftAnswer,
    ToolEnvelope,
    ToolOutcome,
    outcome_of,
)
from haso_house.ports import (
    ActionRunner,
    AuditSink,
    CallGuard,
    ChallengeError,
    ChallengeLedger,
    ClientDirectory,
    Clock,
    HouseError,
    HouseNotSyncedError,
    HouseView,
    IdempotencyConflictError,
    IdSource,
    PolicyDecider,
    RateLimiter,
    TaintLedger,
    Telemetry,
    record_within,
)
from haso_house.usecases.undo import UndoMemory, prior_of


@dataclass(frozen=True, slots=True)
class Proposed:
    """A request resolved on one snapshot: the work, and what only its proposer can say of it.

    `detail` is merged into the `detail` of a run; `say` is spoken after a COMPLETE success only.
    `say_if_clamped` replaces it, as a `partial` answer, when a clamp changed the value: `undo`
    promises the OLD value, so a bounded one is not "Undone.".
    """

    work: ProposedWork
    detail: JsonObject = field(default=EMPTY_OBJECT)
    say: str | None = None
    say_if_clamped: str | None = None


type Propose = Callable[[HouseSnapshot], Awaitable[Proposed | ToolEnvelope]]
"""Resolves a request on the snapshot it is given, or answers why there is nothing to propose."""


@dataclass(frozen=True, slots=True)
class ActuationDeps:
    """Every port the actuation path is composed of, handed over by the composition root."""

    guard: CallGuard
    taint: TaintLedger
    clients: ClientDirectory
    house: HouseView
    policy: PolicyDecider
    runner: ActionRunner
    challenges: ChallengeLedger
    limiter: RateLimiter
    audit: AuditSink
    clock: Clock
    ids: IdSource
    telemetry: Telemetry
    undo: UndoMemory
    limits: EntityLimits = field(default_factory=EntityLimits)  # policy's caps: only NAMED here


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
        dry_run: bool = False,
    ) -> ToolOutcome:
        """Admit, decide and, if allowed, act. Never raises for an expected condition.

        `propose` is asked again, on a NEW snapshot, once a challenge was consumed. `text` is what
        the person said: it goes to the call's audit record and nowhere else. A `dry_run` is
        admitted, charged, decided and audited like any call, and then nothing runs; it READS the
        taint ledger and writes nothing to it, so a replay cannot crowd out the live sessions.
        """
        deps = self._deps
        started = deps.clock.monotonic()
        if dry_run:
            # It opens no round, so it continues none. The adapter's state seal turns such a call
            # away before it gets here; the core does not lean on that.
            confirmation = ConfirmationRound()
        refusal = deps.guard.admit(ctx, charge=not confirmation.is_retry)
        if refusal is not None:
            refusal = _silent_dry_run(refusal) if dry_run else refusal
            return await deps.guard.conclude(ctx, refusal, started, text=text, dry_run=dry_run)
        # From here on "tainted" is what the LEDGER answered. The client's claim only feeds it.
        ask = deps.taint.peek if dry_run else deps.taint.observe
        tainted = ask(ctx.client.client_id, ctx.claims)
        outcome = await _Call(deps, ctx, ref, propose, tainted, confirmation, dry_run).answer()
        if dry_run and isinstance(outcome, ToolEnvelope):
            outcome = _silent_dry_run(outcome)
        envelope = outcome.envelope if isinstance(outcome, PendingConfirmation) else outcome
        await deps.guard.conclude(
            ctx, envelope, started, tainted=tainted, text=text, dry_run=dry_run
        )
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
    dry_run: bool = False

    async def answer(self) -> ToolOutcome:
        """Run a first round or a retry round. House and ledger errors become envelopes."""
        challenge_id = self.confirmation.challenge_id
        try:
            if challenge_id is None:
                return await self._decide()
            with self.deps.telemetry.bound(challenge_id=challenge_id):
                try:
                    return await self._retry(challenge_id)
                except ChallengeError as error:
                    return await self._refused(challenge_id, error)
        except HouseNotSyncedError:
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
                undo_of=self.ref.undo_of,
                dry_run=True if self.dry_run else None,
                serial=deps.policy.serial,
                challenge_id=None if closed is None else closed.challenge.challenge_id,
                tainted=self.tainted,
                wake_word=ctx.claims.wake_word,
            )
            if isinstance(proposal, ToolEnvelope):
                return await self._nothing_proposed(proposal, base, confirmed=closed is not None)
            asked = ProposedAction(
                decision_id,
                ctx.client,
                ctx.tool,
                ctx.claims,
                self.tainted,
                proposal.work,
                dry_run=self.dry_run,
            )
            proof = None if closed is None else closed.proof
            decision = deps.policy.evaluate(asked, self.ref, snapshot, proof)
            recorded = await self._record(_decision_record(base, proposal.work, decision))
            if not recorded and not _hidden_on_the_fast_path(decision, ctx.tool, closed):
                # FAIL CLOSED: attribution lives only in the trail, so without it nothing runs.
                return ToolEnvelope.because(ReasonCode.AUDIT_UNAVAILABLE)
            if self.dry_run:
                return _would(proposal, decision, ctx.tool, deps.limits)
            if isinstance(decision, NeedsConfirmation) and closed is None:
                return await self._open_challenge(decision)
            return await self._carry_out(proposal, decision, closed, snapshot)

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
        self,
        proposed: Proposed,
        decision: Decision,
        closed: ConfirmedChallenge | None,
        snapshot: HouseSnapshot,
    ) -> ToolEnvelope:
        if isinstance(decision, Refused):
            return _refusal(decision, self.ctx.tool, self.deps.limits, confirmed=closed is not None)
        if not isinstance(decision, Approved) or _differs(decision, closed):
            # Asked again WITH a proof, policy wants another one, or decided on something else.
            return ToolEnvelope.because(ReasonCode.POLICY_CHANGED)
        client_id = self.ctx.client.client_id
        if self.ref.undo_of is not None and not self.deps.undo.claim(client_id, self.ref):
            return ToolEnvelope.because(ReasonCode.NOTHING_TO_UNDO)  # another undo got here first
        # BEFORE anything runs: what `undo` puts back.
        prior = prior_of(proposed.work, snapshot, decision.action.entity_ids)
        dispatched = self.deps.clock.monotonic()
        try:
            report = await self.deps.runner.execute(decision.action)
        except IdempotencyConflictError:
            self.deps.undo.release(client_id, self.ref)
            return ToolEnvelope.because(ReasonCode.IDEMPOTENCY_CONFLICT)
        except asyncio.CancelledError:
            # The run goes on without its caller, so what was remembered is no longer the LAST
            # action: better nothing to undo than the wrong thing undone.
            self.deps.undo.forget(client_id)
            raise
        self.deps.undo.after_run(client_id, self.ref, report, prior, dispatched=dispatched)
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
        deps.limiter.refund_mint(ctx.client)  # the cap counts questions nobody said yes to
        await self._record_challenge(challenge_id, AuditEvent.CONSUMED, proof=closed.proof)
        return await self._decide(closed)

    async def _drop(
        self, challenge_id: ChallengeId, reason: ReasonCode, event: AuditEvent = AuditEvent.REFUSED
    ) -> ToolEnvelope:
        """Cancel the challenge, put that on the trail, and answer why. Nothing has run."""
        self.deps.challenges.cancel(challenge_id)
        await self._record_challenge(challenge_id, event, reason)
        return ToolEnvelope.because(reason)

    async def _refused(self, challenge_id: ChallengeId, why: ChallengeError) -> ToolEnvelope:
        """The ledger refused: the call was no retry after all, so it pays like any other call."""
        charged = self.deps.guard.charge(self.ctx)
        if charged is not None:
            return charged
        reason = why.reason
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
        return await record_within(deps.audit, record, deps.clock, deps.telemetry)


def nothing_there(tool: EntryPoint) -> ToolEnvelope:
    """The ONE answer to "nothing there", so that out of scope and absent cannot be told apart.

    Spoken for `act` and `run_routine`; silent on the fast path, where it answers EVERY miss.
    """
    if tool is EntryPoint.HANDLE_UTTERANCE:
        return ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    return ToolEnvelope.because(ReasonCode.NO_MATCH)


def _hidden_on_the_fast_path(
    decision: Decision, tool: EntryPoint, closed: ConfirmedChallenge | None
) -> bool:
    """Whether a lost DECISION record may be passed over: a first-round fast-path "not yours" only.

    Nothing will run, and `audit_unavailable` would tell it from the silent "not there".
    """
    return (
        tool is EntryPoint.HANDLE_UTTERANCE
        and closed is None
        and isinstance(decision, Refused)
        and decision.reason is ReasonCode.OUT_OF_SCOPE
    )


def too_many(limits: EntityLimits) -> ToolEnvelope:
    """The ONE answer to "too many": the cap, never how many matched (what a caller may not see)."""
    detail: JsonObject = {"limit": limits.witness_max_entities}
    return ToolEnvelope.because(ReasonCode.TOO_MANY_TARGETS, detail=detail)


def _refusal(
    decision: Refused, tool: EntryPoint, limits: EntityLimits, *, confirmed: bool
) -> ToolEnvelope:
    if decision.reason is ReasonCode.OUT_OF_SCOPE:
        # Whoever confirmed held a challenge for these very targets: there is nothing to hide
        # from them any more, and "it changed while you waited" is the truth.
        return ToolEnvelope.because(ReasonCode.POLICY_CHANGED) if confirmed else nothing_there(tool)
    if decision.reason is ReasonCode.NEVER_TIER and decision.blocked:
        return ToolEnvelope.because(decision.reason, detail={"blocked": list(decision.blocked)})
    if decision.reason is ReasonCode.TOO_MANY_TARGETS:
        return too_many(limits)
    return ToolEnvelope.because(decision.reason, say=decision.say)  # policy's words, by the cause


def _differs(decision: Approved, closed: ConfirmedChallenge | None) -> bool:
    """Whether an approval is for other targets, or rests on another policy, than the challenge."""
    if closed is None:
        return False
    action, binding = decision.action, closed.challenge.binding
    return action.entity_ids != binding.entity_ids or action.policy_hash != binding.policy_hash


def _silent_dry_run(envelope: ToolEnvelope) -> ToolEnvelope:
    """Any answer as a dry run gives it: the same status and reason, marked, and never spoken."""
    return replace(envelope, say=None, detail={**(envelope.detail or {}), "dry_run": True})


def _would(
    proposed: Proposed, decision: Decision, tool: EntryPoint, limits: EntityLimits
) -> ToolEnvelope:
    """What a dry run answers once policy has decided: nothing ran, and no challenge was opened.

    A refusal is the refusal a real call gets. A confirmation that WOULD be asked is `ok` with
    `would_need`, because nobody is waiting for one. It names what the real call would name: a
    WITNESS round names no entity before the button is pressed, only how many, so here the
    caller reads back the ids it named itself and the count (the rule of a NEVER refusal).
    """
    if isinstance(decision, Refused):
        return _refusal(decision, tool, limits, confirmed=False)
    detail: dict[str, JsonValue] = dict(proposed.detail)
    if isinstance(decision, Approved):
        entity_ids, calls = decision.action.entity_ids, decision.action.calls
        services = tuple(dict.fromkeys(call.service for call in calls))
        detail |= _clamped(decision)
    else:
        entity_ids, services = decision.entity_ids, decision.services
        detail["would_need"] = decision.kind.value
    detail["services"] = sorted(service.dotted for service in services)
    work = proposed.work
    if isinstance(work, EntityAction):  # a routine's script is not the caller's to know
        if isinstance(decision, NeedsConfirmation) and decision.kind is ConfirmationKind.WITNESS:
            detail["count"] = len(entity_ids)
            entity_ids = tuple(i for i in entity_ids if i in work.named_ids)
        detail["would_change"] = sorted(entity_ids)
    return ToolEnvelope.ok(detail=detail)


def _clamped(decision: Approved) -> dict[str, JsonValue]:
    clamp = decision.adjustment
    if clamp is None:
        return {}
    clamped: dict[str, JsonValue] = {"clamp_id": clamp.clamp_id, "requested": clamp.requested}
    return {"clamped": {**clamped, "applied": clamp.applied}}


def _run_answer(report: ExecutionReport, proposed: Proposed, decision: Approved) -> ToolEnvelope:
    """What work that ran came to: `ok`, `partial` with what failed, or nothing responded."""
    if report.is_total_failure:
        return ToolEnvelope.because(ReasonCode.EXECUTION_FAILED)
    detail: dict[str, JsonValue] = {"replayed": report.replayed, **proposed.detail}
    if isinstance(proposed.work, EntityAction):  # a routine's script is not the caller's to know
        detail |= {"changed": list(report.executed_ids), "failed": list(report.failed_ids)}
    detail |= _clamped(decision)
    bounded = proposed.say_if_clamped if decision.adjustment is not None else None
    if report.is_complete and bounded is None:
        return ToolEnvelope.ok(say=proposed.say, detail=detail)
    say = bounded if report.is_complete else None  # None: the words of `some_calls_failed`
    return ToolEnvelope.because(ReasonCode.SOME_CALLS_FAILED, say=say, detail=detail)


def _decision_record(base: AuditRecord, work: ProposedWork, decision: Decision) -> AuditRecord:
    """The DECISION record. It keeps the TRUE reason, `out_of_scope` included."""
    proposed = sorted(e.entity_id for e in work.entities) if isinstance(work, EntityAction) else []
    record = replace(base, outcome=outcome_of(decision), entity_ids=tuple(proposed))
    if isinstance(decision, Refused):
        counted = decision.counted
        return replace(record, reason=decision.reason, tier=decision.tier, entity_count=counted)
    # An approval and a request for confirmation both name a tier, the targets, the policy and
    # the services: a challenge nobody confirms leaves no other record of what was asked.
    if isinstance(decision, Approved):
        decided, services = decision.action, {call.service for call in decision.action.calls}
    else:
        decided, services = decision, set(decision.services)
    return replace(
        record,
        tier=decided.tier,
        entity_ids=record.entity_ids or tuple(sorted(decided.entity_ids)),
        entity_count=len(decided.entity_ids),
        services=tuple(sorted(service.dotted for service in services)),
        policy_hash=decided.policy_hash,
    )

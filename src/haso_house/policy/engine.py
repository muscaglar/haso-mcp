"""The policy engine: places a proposed action in a tier, decides, and alone mints approvals.

Targets arrive RESOLVED. The checks run in this order, which is part of the security design:

1. size      more targets than the policy's cap (12) is `too_many_targets`; nothing is trimmed
2. scope     a target outside the client's key-alone AND witness scopes is `out_of_scope`
3. NEVER     a target on the NEVER list is `never_tier`, for every client
4. services  the frozen service table, then the owner's audited scenes and scripts
5. tier      count, scope, service, label, a missing clamp or a colour the owner did not open
             can need a WITNESS; nothing lowers
6. taint     a tainted session is refused; what a client claims can only raise
7. clamps    a number is brought inside the owner's bounds, BEFORE step 4 reads it; a light is
             planned for what it can take of a look (`planning.py`)
8. confirm   the confirmation still owed, or whether the proof given is enough

`explain` runs the same steps, mints nothing and logs nothing. No entity id is logged.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType

from haso_house.domain import (
    EVIDENCE_CLOCK_TOLERANCE_S,
    KEY_ALONE_SERVICES,
    MAX_CHALLENGE_TTL_S,
    WITNESS_LABEL,
    ActuationRef,
    ApprovalMinter,
    Approved,
    AreaId,
    AuditedTargets,
    Client,
    ConfirmationKind,
    ConfirmationProof,
    Decision,
    DecisionOutcome,
    Entity,
    EntityAction,
    EntityId,
    EntityVerdict,
    EntryPoint,
    EventOrigin,
    HouseService,
    HouseSnapshot,
    LeftOut,
    LookPart,
    NeedsConfirmation,
    NeverRules,
    PolicyDocument,
    PolicyExplanation,
    ProposedAction,
    ReasonCode,
    Refused,
    RoutineId,
    RoutineRun,
    ServiceCall,
    SoftConfirmation,
    SoftConfirmPolicy,
    Tier,
    TurnClaims,
    ValueAdjustment,
    VerdictRule,
    covers,
    outcome_of,
    strictest,
)
from haso_house.policy.planning import plan_target
from haso_house.policy.rules import (
    asked_not_refused,
    group_leaves,
    policy_hash,
    raised_by_count_alone,
    tier_for_count,
)
from haso_house.policy.wording import prompt_for, unavailable_say
from haso_house.ports import (
    Clock,
    LogEvent,
    MetricName,
    PolicyLayer,
    SpanName,
    Telemetry,
    TelemetryValue,
)
from haso_house.service_table import PlannedService, routine_service

_R = ReasonCode
_V = VerdictRule

_MAX_PROOF_AGE = timedelta(seconds=MAX_CHALLENGE_TTL_S)
"""A proof older than one challenge lifetime proves nothing about THIS request."""

_CLOCK_TOLERANCE = timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)

_REFUSALS: tuple[tuple[VerdictRule, ReasonCode], ...] = (
    (_V.OUT_OF_SCOPE, _R.OUT_OF_SCOPE),
    (_V.NEVER_RULE, _R.NEVER_TIER),
    (_V.UNAUDITED_SCENE, _R.OUT_OF_SCOPE),
    (_V.UNDECLARED_SCRIPT, _R.UNKNOWN_ROUTINE),
    (_V.NOT_IN_SERVICE_TABLE, _R.UNSUPPORTED_ACTION),
)
"""The verdicts that refuse a WHOLE request, in the order they are looked for across its targets.
Scope precedes NEVER, so a NEVER refusal only ever concerns what the caller may already see."""

_ASKED: Mapping[ConfirmationKind, ReasonCode] = MappingProxyType(
    {
        ConfirmationKind.SOFT: _R.SOFT_CONFIRMATION_REQUIRED,
        ConfirmationKind.WITNESS: _R.WITNESS_REQUIRED,
    }
)


@dataclass(frozen=True, slots=True)
class _Case:
    """One evaluation's inputs, as the SERVER reads them, with one `now` for every check."""

    proposal: ProposedAction
    snapshot: HouseSnapshot
    entities: tuple[Entity, ...]
    proof: ConfirmationProof | None
    now: datetime


@dataclass(frozen=True, slots=True)
class _Target:
    """One target as judged: its verdict and, when it may be acted on, what would be called."""

    verdict: EntityVerdict
    planned: PlannedService | None = None
    adjustment: ValueAdjustment | None = None
    left_out: frozenset[LookPart] = frozenset()


@dataclass(frozen=True, slots=True)
class _Stopped:
    """A refused proposal: why, the tier it reached, and the NEVER targets the caller NAMED."""

    reason: ReasonCode
    verdicts: tuple[EntityVerdict, ...] = ()
    tier: Tier | None = None
    blocked: tuple[EntityId, ...] = ()
    say: str | None = None


@dataclass(frozen=True, slots=True)
class _Allowed:
    """A proposal that may go ahead: its tier, its exact calls, and the confirmation still owed."""

    verdicts: tuple[EntityVerdict, ...]
    tier: Tier
    calls: tuple[ServiceCall, ...]
    adjustment: ValueAdjustment | None
    owed: ConfirmationKind | None
    many: bool = False  # asked about because of how MANY things: the question says the number
    left_out: LeftOut = MappingProxyType({})

    @property
    def reason(self) -> ReasonCode | None:
        """The reason code of the confirmation that is owed, if one is."""
        return None if self.owed is None else _ASKED[self.owed]


class PolicyEngine:
    """The gate. Implements the `PolicyDecider` and `PolicyExplainer` ports."""

    def __init__(
        self,
        document: PolicyDocument,
        never: NeverRules,
        audited: AuditedTargets,
        minter: ApprovalMinter,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._document = document
        self._never = never
        self._audited = audited
        self._minter = minter
        self._clock = clock
        self._telemetry = telemetry

    @property
    def serial(self) -> int:
        """The serial of the policy document in force; reported by `node_hello`."""
        return self._document.serial

    def evaluate(
        self,
        proposal: ProposedAction,
        ref: ActuationRef,
        snapshot: HouseSnapshot,
        proof: ConfirmationProof | None = None,
    ) -> Decision:
        """Place `proposal` in a tier and decide. `ref` is copied into an approval, never read."""
        started = self._clock.monotonic()
        with self._telemetry.span(SpanName.POLICY_EVALUATE) as span:
            case = self._case(proposal, snapshot, proof)
            self._report_never(case.entities)
            found = self._settle(case)
            decision = self._decide(case, ref, found)
            outcome = outcome_of(decision)
            facts: dict[str, TelemetryValue] = {
                "outcome": outcome,
                "tier": found.tier,
                "reason": found.reason,
                "entity_count": len(case.entities),
            }
            span.set(**facts)
            self._telemetry.event(
                LogEvent.POLICY_DECISION,
                confirmed=proof is not None,
                policy_serial=self.serial,
                dry_run=proposal.dry_run,
                **facts,
            )
        self._telemetry.count(
            MetricName.POLICY_DECISIONS,
            tool=proposal.tool,
            tier=found.tier,
            outcome=outcome,
            dry_run=proposal.dry_run,
        )
        elapsed = self._clock.monotonic() - started
        self._telemetry.observe(MetricName.POLICY_EVALUATE_DURATION, elapsed)
        return decision

    def readable(
        self, client: Client, entities: Sequence[Entity], snapshot: HouseSnapshot
    ) -> tuple[Entity, ...]:
        """Return, in order, the entities `client` may READ: inside a scope and not NEVER."""
        areas = snapshot.areas
        return tuple(
            e for e in entities if _reach(client, e, areas) and self._never.match(e) is None
        )

    def explain(self, proposal: ProposedAction, snapshot: HouseSnapshot) -> PolicyExplanation:
        """Describe the decision `evaluate` would take, with the TRUE reason. Mints nothing."""
        found = self._settle(self._case(proposal, snapshot, None))
        if isinstance(found, _Stopped):
            return PolicyExplanation(
                outcome=DecisionOutcome.REFUSED,
                tier=found.tier,
                reason=found.reason,
                confirmation=None,
                verdicts=found.verdicts,
                policy_serial=self.serial,
            )
        asks = found.owed is not None
        return PolicyExplanation(
            outcome=DecisionOutcome.NEEDS_CONFIRMATION if asks else DecisionOutcome.APPROVED,
            tier=found.tier,
            reason=found.reason,
            confirmation=found.owed,
            verdicts=found.verdicts,
            policy_serial=self.serial,
            services=tuple(dict.fromkeys(call.service for call in found.calls)),
            adjustment=found.adjustment,
            left_out=found.left_out,
        )

    def _case(
        self, proposal: ProposedAction, snapshot: HouseSnapshot, proof: ConfirmationProof | None
    ) -> _Case:
        """Gather the inputs. Each DISTINCT target is read from the snapshot where it has it.

        A group stands for its members; one that cannot be read leaves nothing to act on.
        """
        if not proposal.claims.well_formed:
            # Read as "tainted, no wake word, nothing said", whatever the claim's own flags say.
            proposal = replace(proposal, claims=TurnClaims.untrusted())
        work = proposal.work
        if isinstance(work, RoutineRun):  # a routine's one target is its script, looked up here
            routine = self._document.routine(work.routine)
            script = None if routine is None else snapshot.by_ref(routine.script)
            entities = () if script is None else (script,)
        else:  # an action, or a scene's: one part per light
            named = (snapshot.entity(e.entity_id) or e for e in work.entities)
            entities = group_leaves(snapshot, named) or ()
        return _Case(proposal, snapshot, entities, proof, self._clock.now())

    def _settle(self, case: _Case) -> _Stopped | _Allowed:
        """Run every check, in the module's order. Shared by `evaluate` and `explain`."""
        work, entities = case.proposal.work, case.entities
        if not entities:  # nothing to act on: no target, or no such routine or script
            is_routine = isinstance(work, RoutineRun)
            return _Stopped(_R.UNKNOWN_ROUTINE if is_routine else _R.OUT_OF_SCOPE)
        caps = self._document.limits.lowered_to(case.proposal.client.key_alone.max_entities)
        by_count = tier_for_count(len(entities), caps)  # a group is its members, each once
        if by_count is None:
            return _Stopped(_R.TOO_MANY_TARGETS)
        if isinstance(work, RoutineRun):
            judged = [self._judge_script(case.proposal.tool, work.routine, entities[0])]
        else:  # a group in a scene's place stands for lights no part of it sets: out of scope
            judged = [self._judge(case, work.part_for(e.entity_id), e) for e in entities]
        verdicts = tuple(target.verdict for target in judged)
        seen = {verdict.rule for verdict in verdicts}
        refusal = next((reason for rule, reason in _REFUSALS if rule in seen), None)
        if refusal is _R.NEVER_TIER:
            # ONLY ids the caller wrote out itself are named back: never a described target.
            named = frozenset[EntityId]() if isinstance(work, RoutineRun) else work.named_ids
            never = {v.entity_id for v in verdicts if v.tier is Tier.NEVER}
            return _Stopped(refusal, verdicts, Tier.NEVER, tuple(sorted(never & named)))
        if refusal is not None:
            return _Stopped(refusal, verdicts)
        client, count = case.proposal.client, len(entities)
        tiers = [v.tier for v in verdicts if v.tier is not None]
        alone = raised_by_count_alone(by_count, tiers)  # only the NUMBER asks for a witness
        many = alone and asked_not_refused(client, caps, count)  # then a yes stands in for it
        tier = strictest(Tier.KEY_ALONE if many else by_count, *tiers)
        objection = _objection(case, tier)
        if objection is not None:
            say = unavailable_say(objection, client, caps, count, alone)
            return _Stopped(objection, verdicts, tier, say=say)
        adjustment = next((t.adjustment for t in judged if t.adjustment is not None), None)
        owed = _owed(case, tier, self._document.soft_confirm, many)
        left = MappingProxyType({t.verdict.entity_id: t.left_out for t in judged if t.left_out})
        return _Allowed(verdicts, tier, _calls(judged), adjustment, owed, many, left)

    def _judge(self, case: _Case, work: EntityAction | None, entity: Entity) -> _Target:
        """Steps 2 to 5, and the clamp, for one target of `act`, the fast path or a scene."""
        entity_id = entity.entity_id
        known = entity_id in case.snapshot.entities
        reach = _reach(case.proposal.client, entity, case.snapshot.areas) if known else None
        if reach is None or work is None:
            return _Target(EntityVerdict(entity_id, None, _V.OUT_OF_SCOPE))
        never = self._never.match(entity)
        if never is not None:
            return _Target(EntityVerdict(entity_id, Tier.NEVER, _V.NEVER_RULE, never.rule_id))
        transcript = case.proposal.claims.transcript
        plan = plan_target(work, entity, case.snapshot, self._document, transcript)
        planned = plan.planned
        if planned is None:
            return _Target(EntityVerdict(entity_id, None, _V.NOT_IN_SERVICE_TABLE))
        if not self._audited.permits(planned.service, entity):
            return _Target(EntityVerdict(entity_id, None, _V.UNAUDITED_SCENE))
        raised = _witness_rule(reach, planned.service, entity, plan.unbounded)
        tier = Tier.KEY_ALONE if raised is None else Tier.WITNESS
        verdict = EntityVerdict(entity_id, tier, raised or reach, clamp=plan.clamp)
        return _Target(verdict, planned, plan.adjustment, plan.left_out)

    def _judge_script(self, tool: EntryPoint, routine_id: RoutineId, script: Entity) -> _Target:
        """Steps 3 to 5 for a routine's script: WITNESS unless the owner marked it key-alone."""
        entity_id, service = script.entity_id, routine_service()
        never = self._never.match(script)
        if never is not None:
            return _Target(EntityVerdict(entity_id, Tier.NEVER, _V.NEVER_RULE, never.rule_id))
        if script.domain != service.domain or not self._audited.permits(service, script):
            # Also a routine whose reference resolves to something that is not a script at all.
            return _Target(EntityVerdict(entity_id, None, _V.UNDECLARED_SCRIPT))
        if tool is not EntryPoint.RUN_ROUTINE:  # a script is only ever turned on by run_routine
            return _Target(EntityVerdict(entity_id, None, _V.NOT_IN_SERVICE_TABLE))
        routine = self._document.routine(routine_id)
        if routine is not None and routine.key_alone and WITNESS_LABEL not in script.labels:
            verdict = EntityVerdict(entity_id, Tier.KEY_ALONE, _V.KEY_ALONE_ROUTINE)
        else:
            verdict = EntityVerdict(entity_id, Tier.WITNESS, _V.WITNESS_SERVICE)
        return _Target(verdict, PlannedService(service, {}))

    def _decide(self, case: _Case, ref: ActuationRef, found: _Stopped | _Allowed) -> Decision:
        """Turn what was found into a decision. The only place an approval is minted."""
        proposal = case.proposal
        decision_id, client = proposal.decision_id, proposal.client
        if isinstance(found, _Stopped):
            counted = len(case.entities)
            return Refused(decision_id, found.reason, found.tier, found.blocked, counted, found.say)
        tier, calls, owed = found.tier, found.calls, found.owed
        policy = self._document
        digest = policy_hash(
            self.serial, client, case.entities, tier, calls, policy.limits, policy.weather
        )
        if owed is not None:
            ids = tuple(entity.entity_id for entity in case.entities)
            services = tuple(dict.fromkeys(call.service for call in calls))
            prompt = prompt_for(proposal.work, case.entities, case.snapshot, owed, found.many)
            return NeedsConfirmation(decision_id, owed, tier, ids, digest, prompt, services)
        action = self._minter.mint(
            decision_id=decision_id,
            client_id=client.client_id,
            tool=proposal.tool,
            tier=tier,
            calls=calls,
            ref=ref,
            policy_hash=digest,
            approved_at=case.now,
            proof=case.proof,
        )
        if found.adjustment is not None:
            self._telemetry.event(LogEvent.POLICY_CLAMPED, clamp_id=found.adjustment.clamp_id)
        return Approved(action, found.adjustment, found.left_out)

    def _report_never(self, entities: Sequence[Entity]) -> None:
        """Log every NEVER rule the targets fall under, whatever reason the refusal will name."""
        matches = (self._never.match(entity) for entity in entities)
        hits = Counter(rule.rule_id for rule in matches if rule is not None)
        for rule_id, n in sorted(hits.items()):
            self._telemetry.event(LogEvent.POLICY_NEVER_BLOCKED, rule_id=rule_id, entity_count=n)
            self._telemetry.count(MetricName.NEVER_BLOCKS, layer=PolicyLayer.ENGINE)


def _reach(client: Client, entity: Entity, areas: Container[AreaId]) -> VerdictRule | None:
    """Return the scope that puts `entity` within the client's reach. None denies: the default.

    `covers` decides; this only names the scope, for the verdict and the reach list.
    """
    if covers(client.key_alone, entity, areas):
        pinned = entity.ref in client.key_alone.shared
        return _V.KEY_ALONE_SHARED if pinned else _V.KEY_ALONE_AREA
    if covers(client.witness_scope, entity, areas):
        return _V.WITNESS_SCOPE
    return None


def _witness_rule(
    reach: VerdictRule, service: HouseService, entity: Entity, unbounded: VerdictRule | None
) -> VerdictRule | None:
    """Return the rule that makes one supported, in-scope target need a witness, if any does.

    `unbounded` is the planner's: a number no clamp bounds, a colour the owner did not open.
    """
    if reach is _V.WITNESS_SCOPE:
        return reach
    if service not in KEY_ALONE_SERVICES:
        return _V.WITNESS_SERVICE
    if WITNESS_LABEL in entity.labels:
        return _V.WITNESS_LABEL
    return unbounded


def _calls(judged: Sequence[_Target]) -> tuple[ServiceCall, ...]:
    """One call per service and data, with explicit ids in order: what was checked is what runs."""
    groups: dict[tuple[object, ...], tuple[PlannedService, list[EntityId]]] = {}
    plans = [(t.planned, t.verdict.entity_id) for t in judged if t.planned is not None]
    for planned, entity_id in plans:
        key = (planned.service, *planned.data.items())
        groups.setdefault(key, (planned, []))[1].append(entity_id)
    return tuple(ServiceCall(p.service, tuple(ids), p.data) for p, ids in groups.values())


def _objection(case: _Case, tier: Tier) -> ReasonCode | None:
    """Steps 6 and 8: why an otherwise allowed proposal is refused after all, if it is."""
    proposal, claims = case.proposal, case.proposal.claims
    # A claim can only RAISE what the server already holds.
    tainted = proposal.session_tainted or claims.tainted
    # Speech that followed a wake word reached the fast path with no model in between.
    attended = proposal.tool is EntryPoint.HANDLE_UTTERANCE and claims.wake_word
    if tainted and not attended:
        return _R.TAINTED_SESSION
    pin = proposal.client.witness_pin
    if tier is Tier.WITNESS and (pin is None or case.snapshot.by_ref(pin) is None):
        return _R.WITNESS_UNAVAILABLE
    if case.proof is not None and not _is_enough(case.proof, proposal.client, tier, case.now):
        return _R.CHALLENGE_MISMATCH
    return None


def _owed(case: _Case, tier: Tier, soft: SoftConfirmPolicy, many: bool) -> ConfirmationKind | None:
    """Step 8: which confirmation is still owed. A soft one is only ever asked for KEY_ALONE."""
    if case.proof is not None:
        return None
    if tier is Tier.WITNESS:
        return ConfirmationKind.WITNESS
    claims = case.proposal.claims
    unattended = soft.when_no_wake_word and not claims.wake_word
    over_media = soft.when_media_playing and claims.media_playing
    return ConfirmationKind.SOFT if unattended or over_media or many else None


def _is_enough(proof: ConfirmationProof, client: Client, tier: Tier, now: datetime) -> bool:
    """Whether `proof` is fresh, strong enough for `tier`, and bound to this client and its pin."""
    if isinstance(proof, SoftConfirmation):
        # A client's own yes never opens the WITNESS tier.
        return tier is Tier.KEY_ALONE and _is_fresh(proof.accepted_at, now)
    return (
        proof.client_id == client.client_id
        and proof.witness == client.witness_pin
        and proof.origin is EventOrigin.LOCAL
        and _is_fresh(proof.observed_at, now, ahead=_CLOCK_TOLERANCE)
    )


def _is_fresh(stamped: datetime, now: datetime, *, ahead: timedelta = timedelta(0)) -> bool:
    """Whether a proof's time is zoned, at most `ahead` of `now` and one challenge lifetime old.

    Never wider than `ApprovedAction`'s own bounds, or minting would raise inside `evaluate`.
    """
    return stamped.utcoffset() is not None and -ahead <= now - stamped <= _MAX_PROOF_AGE

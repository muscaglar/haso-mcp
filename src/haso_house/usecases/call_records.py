"""What the audit trail keeps of ONE call on the actuation path, built here and written there.

A DECISION record says what policy made of the call, a CHALLENGE record what became of a question
or of a wait for the button. Pure: when each is written, and what a lost one costs, is
`actuation`'s to say (docs/CONTRACTS.md section 9).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from haso_house.domain import (
    Approved,
    AuditKind,
    AuditRecord,
    CallContext,
    ConfirmationKind,
    ConfirmationProof,
    Decision,
    EntityAction,
    EntryPoint,
    Evidence,
    ProposedAction,
    ReasonCode,
    Refused,
    RoutineRun,
    SceneRun,
    Tier,
    outcome_of,
)


def call_record(ctx: CallContext, kind: AuditKind, at: datetime) -> AuditRecord:
    """What every record of this call shares: when, who asked, and through which tool."""
    return AuditRecord(
        at=at,
        kind=kind,
        request_id=ctx.request_id,
        client_id=ctx.client.client_id,
        client_kind=ctx.client.kind,
        session_id=ctx.claims.session_id,
        tool=ctx.tool,
    )


def challenge_record(
    base: AuditRecord,
    ctx: CallContext,
    proof: ConfirmationProof | None,
    kind: ConfirmationKind | None,
) -> AuditRecord:
    """`base`, with the client's own rule for a question, and what the server saw of a press."""
    record = base
    if kind is ConfirmationKind.SOFT:  # a press is policy's own to ask for
        runs = ctx.tool is EntryPoint.RUN_ROUTINE
        record = replace(record, confirm=ctx.client.own_rule(routine=runs))
    if isinstance(proof, Evidence):
        record = replace(record, evidence_kind=proof.kind, evidence_entity=proof.entity_id)
    return record


def decision_record(base: AuditRecord, asked: ProposedAction, decision: Decision) -> AuditRecord:
    """The DECISION record. It keeps the TRUE reason, `out_of_scope` included.

    Of a scene's run it names the scene, by its id: the name is somebody's words. Of a routine
    that the client's own list leaves out it names the routine: no other field would say which.
    The length of time a routine was asked for is kept whatever came of it.
    """
    work, client = asked.work, asked.client
    runs = work.routine if isinstance(work, RoutineRun) else None
    acted = isinstance(work, EntityAction | SceneRun)
    proposed = sorted(e.entity_id for e in work.entities) if acted else []
    scene = work.scene if isinstance(work, SceneRun) else None
    minutes = work.minutes if isinstance(work, RoutineRun) else None
    record = replace(base, outcome=outcome_of(decision), entity_ids=tuple(proposed))
    record = replace(record, scene_id=scene, for_minutes=minutes)
    if isinstance(decision, Refused):
        counted, reason = decision.counted, decision.reason
        left_out = runs if reason is ReasonCode.OUT_OF_SCOPE else None
        record = replace(record, tier=decision.tier, routine=left_out)
        return replace(record, reason=reason, entity_count=counted)
    # An approval and a request for confirmation both name a tier, the targets, the policy and
    # the services: a challenge nobody confirms leaves no other record of what was asked.
    if isinstance(decision, Approved):
        decided, services = decision.action, {call.service for call in decision.action.calls}
    else:
        decided, services = decision, set(decision.services)
    alone = decided.tier is Tier.KEY_ALONE  # what needs a press is asked about by policy
    return replace(
        record,
        confirm=client.own_rule(routine=runs is not None) if alone else None,
        tier=decided.tier,
        entity_ids=record.entity_ids or tuple(sorted(decided.entity_ids)),
        entity_count=len(decided.entity_ids),
        services=tuple(sorted(service.dotted for service in services)),
        policy_hash=decided.policy_hash,
    )

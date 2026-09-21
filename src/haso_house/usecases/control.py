"""The three actuating tools: `act`, `run_routine` and the harness-only `handle_utterance`.

Each only says how its request becomes proposed work on a snapshot. Whether it may run is decided
on the path in `haso_house.usecases.actuation`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from haso_house.domain import (
    ActRequest,
    ActuationRef,
    CallContext,
    ConfirmationRound,
    EntityAction,
    EntryPoint,
    FastPathMiss,
    HouseSnapshot,
    ReasonCode,
    ResolutionStatus,
    Routine,
    RoutineRequest,
    RoutineRun,
    ToolEnvelope,
    ToolOutcome,
    UtteranceRequest,
)
from haso_house.ports import TargetLookup, UtterancePlanner
from haso_house.usecases.actuation import (
    ActuationDeps,
    ActuationPipeline,
    Proposed,
    nothing_there,
)


class ControlService:
    """Implements `ControlUseCase`: one action on resolved entities, or one declared routine."""

    def __init__(
        self, deps: ActuationDeps, lookup: TargetLookup, *, routines: Iterable[Routine]
    ) -> None:
        """Only `say` is read from `routines`; whether one exists or may run is for policy."""
        self._pipeline = ActuationPipeline(deps)
        self._lookup = lookup
        self._sentences = {routine.routine_id: routine.say for routine in routines}

    async def act(
        self, ctx: CallContext, request: ActRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Resolve, decide and, if allowed, carry out one action. A complete success is silent."""
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.ACT)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            # The caller's area comes from its key (`ctx.client`), never from an argument.
            resolution = self._lookup.resolve(request.targets, ctx.client, snapshot)
            if resolution.status is ResolutionStatus.EMPTY_SELECTOR:
                return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
            if resolution.status is not ResolutionStatus.MATCHED:
                # An unknown entity, an unknown area and no match all read like "out of scope".
                return nothing_there(ctx.tool)
            named = frozenset(request.targets.entity_ids)
            work = EntityAction(
                request.kind, resolution.entities, request.value, request.unit, named_ids=named
            )
            return Proposed(work)

        return await self._pipeline.decide_and_act(ctx, ref, propose, confirmation)

    async def run_routine(
        self, ctx: CallContext, request: RoutineRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Run one routine declared in policy.yaml. A complete success says the routine's `say`."""
        ctx = replace(ctx, tool=EntryPoint.RUN_ROUTINE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            del snapshot  # the policy engine resolves the routine's script on the snapshot itself
            sentence = self._sentences.get(request.routine)
            return Proposed(RoutineRun(request.routine), {"routine": request.routine}, sentence)

        return await self._pipeline.decide_and_act(ctx, ref, propose, confirmation)


class FastPathService:
    """Implements `FastPathUseCase`: recognise without executing, then exactly as `act`."""

    def __init__(self, deps: ActuationDeps, planner: UtterancePlanner) -> None:
        self._pipeline = ActuationPipeline(deps)
        self._planner = planner

    async def handle_utterance(
        self, ctx: CallContext, request: UtteranceRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Handle a sentence, or answer a silent `miss` so that the client falls through."""
        ctx = replace(ctx, tool=EntryPoint.HANDLE_UTTERANCE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            # Recognise FIRST, in a tainted session too: taint is a rule policy applies to the
            # plan. Checked earlier it would refuse every follow-up sentence of a tainted session;
            # checked between the plan and policy it would tell a caller which names exist.
            plan = await self._planner.plan(request.text, request.language, ctx.client, snapshot)
            if isinstance(plan, FastPathMiss):
                return nothing_there(ctx.tool)  # WHY it missed stays in the planner's telemetry
            # No `named_ids`: the person described the targets, so a refusal must not name them.
            work = EntityAction(plan.kind, plan.entities, plan.value, plan.unit)
            return Proposed(work, {"intent": plan.intent})

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, text=request.text
        )

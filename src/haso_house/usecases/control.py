"""`act` and `run_routine`: actuation a language model asks for.

Both tools follow the actuation path of `haso_house.usecases.actuation`. This module only says how
each request becomes work on a given snapshot: `act` resolves its selector to EVERY matching
entity, `run_routine` names a routine whose script the policy engine looks up itself. Whether
either may run, and what has to confirm it first, is not decided here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from haso_house.domain.actions import ActRequest, RoutineRequest
from haso_house.domain.approved import ActuationRef
from haso_house.domain.confirmation import ConfirmationRound, ToolOutcome
from haso_house.domain.context import CallContext
from haso_house.domain.decisions import EntityAction, RoutineRun
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.policy_rules import Routine
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.resolution import ResolutionStatus
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import TargetLookup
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
        """Compose the service.

        Args:
            deps: The ports of the actuation path.
            lookup: Turns a selector into entities. It applies no permission; policy does.
            routines: The routines of the policy document in force. REQUIRED, because no port
                carries a routine's sentence: left out, `run_routine` would run and say nothing,
                and nothing would fail. Only `say` is read here. Whether a routine exists, and
                whether it may run, is the policy engine's decision alone.
        """
        self._pipeline = ActuationPipeline(deps)
        self._lookup = lookup
        self._sentences = {routine.routine_id: routine.say for routine in routines}

    async def act(
        self, ctx: CallContext, request: ActRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Resolve, decide and, if allowed, carry out one action. A complete success is silent."""
        # Admitted, bound and audited as the tool this IS, whatever an adapter wrote into `ctx`.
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

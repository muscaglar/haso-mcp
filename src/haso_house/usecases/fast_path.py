"""`handle_utterance`: the harness-only fast path, a plain sentence acted on without a model.

The house is asked what the sentence WOULD do, never to do it. What comes back is a plan with
explicit entities, and from there the sentence follows the actuation path of
`haso_house.usecases.actuation` exactly like an `act` call: policy, confirmation if needed, the
executor. Every miss is SILENT, so that the words can go on to the client's language model.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain.actions import UtteranceRequest
from haso_house.domain.approved import ActuationRef
from haso_house.domain.confirmation import ConfirmationRound, ToolOutcome
from haso_house.domain.context import CallContext
from haso_house.domain.decisions import EntityAction
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.recognition import FastPathMiss
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import UtterancePlanner
from haso_house.usecases.actuation import (
    ActuationDeps,
    ActuationPipeline,
    Proposed,
    nothing_there,
)


class FastPathService:
    """Implements `FastPathUseCase`: recognise without executing, then exactly as `act`."""

    def __init__(self, deps: ActuationDeps, planner: UtterancePlanner) -> None:
        self._pipeline = ActuationPipeline(deps)
        self._planner = planner

    async def handle_utterance(
        self, ctx: CallContext, request: UtteranceRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Handle a sentence, or answer a silent `miss` so that the client falls through."""
        # Admitted, bound and audited as the tool this IS, whatever an adapter wrote into `ctx`.
        ctx = replace(ctx, tool=EntryPoint.HANDLE_UTTERANCE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            # RECOGNISE FIRST, in a tainted session too. Taint is a rule POLICY applies to the
            # plan, after scope and NEVER. Checked ahead of recognition it would answer every
            # follow-up sentence of a tainted session with a spoken refusal, whatever it was
            # about; checked between the plan and policy it would tell a caller which names exist.
            plan = await self._planner.plan(request.text, request.language, ctx.client, snapshot)
            if isinstance(plan, FastPathMiss):
                return nothing_there(ctx.tool)  # WHY it missed stays in the planner's telemetry
            # No `named_ids`: the person described the targets, so a refusal must not name them.
            work = EntityAction(plan.kind, plan.entities, plan.value, plan.unit)
            return Proposed(work, {"intent": plan.intent})

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, text=request.text
        )

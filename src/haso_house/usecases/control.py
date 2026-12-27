"""The four actuating tools: `act`, `run_routine`, `undo` and the harness-only `handle_utterance`.

Each only says how its request becomes proposed work on a snapshot. Whether it may run is decided
on the path in `haso_house.usecases.actuation`. A sentence that names a routine, whole, is that
routine's `run_routine` from the first step on; one that names an agent scene the speaker may see
is planned as that scene's run (`haso_house.usecases.agent_scenes`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from haso_house.domain import (
    SPOKEN_OFF,
    ActRequest,
    ActuationRef,
    CallContext,
    ConfirmationRound,
    EntityAction,
    EntryPoint,
    FastPathMiss,
    HouseSnapshot,
    JsonValue,
    NamedRoutine,
    ReasonCode,
    ResolutionStatus,
    Routine,
    RoutineId,
    RoutineNames,
    RoutineRequest,
    RoutineRun,
    SpokenForms,
    TargetSelector,
    ToolEnvelope,
    ToolOutcome,
    UndoRequest,
    UtteranceRequest,
    args_digest,
)
from haso_house.ports import (
    Clock,
    FastPathOutcome,
    TargetLookup,
    UtterancePlanner,
)
from haso_house.usecases.actuation import ActuationDeps, ActuationPipeline
from haso_house.usecases.agent_scenes import SceneRuns
from haso_house.usecases.answers import Proposed, nothing_there, too_many
from haso_house.usecases.named_plans import report_named_plan
from haso_house.usecases.undo import UNDONE, UNDONE_WITHIN_BOUNDS


class ControlService:
    """Implements `ControlUseCase`: one action on resolved entities, or one declared routine."""

    def __init__(
        self,
        deps: ActuationDeps,
        lookup: TargetLookup,
        *,
        routines: Iterable[Routine],
        spoken: SpokenForms = SPOKEN_OFF,
    ) -> None:
        """Only what is SAID is read from `routines`: if one exists or may run is for policy.

        `spoken` words the end of a run for a length of time ("until ten past two").
        """
        self._pipeline = ActuationPipeline(deps)
        self._undo = deps.undo
        self._limits = deps.limits
        self._lookup = lookup
        self._routines = {routine.routine_id: routine for routine in routines}
        self._spoken = spoken
        self._clock = deps.clock

    async def act(
        self, ctx: CallContext, request: ActRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Resolve, decide and, if allowed, carry out one action. A complete success is silent."""
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.ACT)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            if len(request.targets.entity_ids) > self._limits.witness_max_entities:
                # Refused for what was WRITTEN, before the house is asked: a list padded with one
                # foreign id would otherwise tell, by "too many" or "not there", if that id exists.
                return too_many(self._limits)
            # The caller's area comes from its key (`ctx.client`), never from an argument.
            resolution = self._lookup.resolve(
                request.targets, ctx.client, snapshot, kind=request.kind
            )
            if resolution.status is ResolutionStatus.EMPTY_SELECTOR:
                return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
            if resolution.status is not ResolutionStatus.MATCHED:
                # An unknown entity, an unknown area and no match all read like "out of scope".
                return nothing_there(ctx.tool)
            named = frozenset(request.targets.entity_ids)
            work = EntityAction(
                request.kind,
                resolution.entities,
                request.value,
                request.unit,
                named_ids=named,
                look=request.look,
            )
            return Proposed(work)

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, dry_run=request.dry_run
        )

    async def run_routine(
        self, ctx: CallContext, request: RoutineRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Run one routine declared in policy.yaml. A complete success says the routine's `say`.

        With `for_minutes` it says that of the routine's `length` instead.
        """
        ctx = replace(ctx, tool=EntryPoint.RUN_ROUTINE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            del snapshot  # the policy engine resolves the routine's script on the snapshot itself
            routine, minutes = self._routines.get(request.routine), request.for_minutes
            say = None if routine is None else _reply(routine, minutes, self._spoken, self._clock)
            return _routine_run(request.routine, minutes, say)

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, dry_run=request.dry_run
        )

    async def undo(
        self, ctx: CallContext, request: UndoRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Put back what the caller's last executed action changed, as an ordinary action."""
        ctx = replace(ctx, tool=EntryPoint.UNDO)
        last = self._undo.last(ctx.client.client_id, request.idempotency_key)
        undo_of = None if last is None else last.decision_id
        # Bound to the action it reverses: a retry after another action ran fits no challenge.
        digest = args_digest({"undo_of": undo_of})
        ref = ActuationRef(ctx.request_id, request.idempotency_key, digest, undo_of)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            if last is None:
                return ToolEnvelope.because(ReasonCode.NOTHING_TO_UNDO)
            if last.restore is None:
                return ToolEnvelope.because(ReasonCode.NOT_UNDOABLE)
            targets = TargetSelector(entity_ids=last.entity_ids)
            resolution = self._lookup.resolve(targets, ctx.client, snapshot)
            if resolution.status is not ResolutionStatus.MATCHED:
                return ToolEnvelope.because(ReasonCode.NOT_UNDOABLE)  # a target is gone
            # No `named_ids`: the caller named nothing, so a refusal names nothing back.
            restore = last.restore
            work = EntityAction(restore.kind, resolution.entities, restore.value, look=restore.look)
            # A mute of players that cannot mute is put back with the volumes IT found.
            return Proposed(
                work,
                say=UNDONE,
                say_if_clamped=UNDONE_WITHIN_BOUNDS,
                volumes_before_mute=last.volumes,
            )

        return await self._pipeline.decide_and_act(ctx, ref, propose, confirmation)


class FastPathService:
    """Implements `FastPathUseCase`: recognise without executing, then exactly as `act`.

    A sentence that names a routine of policy.yaml, whole, is not recognised: it is that
    routine's `run_routine`, for a client whose key opens that tool. Nor is one that names an
    agent scene the speaker may see: it is planned as that scene's run.
    """

    def __init__(
        self,
        deps: ActuationDeps,
        planner: UtterancePlanner,
        *,
        routines: Iterable[Routine] = (),
        scenes: SceneRuns | None = None,
        spoken: SpokenForms = SPOKEN_OFF,
    ) -> None:
        """`routines` are policy.yaml's; `scenes` the agent scenes, None when policy keeps none.

        `spoken` words the end of a run for a length of time, as in `ControlService`.
        """
        self._pipeline = ActuationPipeline(deps)
        self._planner = planner
        self._telemetry = deps.telemetry
        self._names = RoutineNames.of(routines)
        self._scenes = scenes
        self._spoken = spoken
        self._clock = deps.clock

    async def handle_utterance(
        self, ctx: CallContext, request: UtteranceRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Handle a sentence, or answer a silent `miss` so that the client falls through."""
        named = self._names.named(request.text, ctx.client)
        if named is not None:
            return await self._run_routine(named, ctx, request, confirmation)
        scenes = self._scenes
        scene = None if scenes is None else scenes.spoken(request.text, ctx.client)
        if scenes is not None and scene is not None:  # before Home Assistant, as a routine is
            return await scenes.run_spoken(scene, ctx, request, confirmation)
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
            work = EntityAction(plan.kind, plan.entities, plan.value, plan.unit, look=plan.look)
            return Proposed(work, {"intent": plan.intent}, sentence=True)

        # The name of a scene, though it was not run: the house is not synced, or the scene is
        # another room's. It is somebody's words all the same, and the trail never holds it.
        a_scene = scenes is not None and scenes.book.named(request.text) is not None
        text = None if a_scene else request.text
        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, text=text, dry_run=request.dry_run
        )

    async def _run_routine(
        self,
        named: NamedRoutine,
        ctx: CallContext,
        request: UtteranceRequest,
        confirmation: ConfirmationRound,
    ) -> ToolOutcome:
        """The sentence named a routine, whole: the call IS that routine's `run_routine`.

        Admitted, decided, confirmed and audited as `run_routine`, the one tool that turns a
        script on. It keeps the sentence's idempotency key and digest, and its words for the trail.
        """
        ctx = replace(ctx, tool=EntryPoint.RUN_ROUTINE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            del snapshot  # as for `run_routine`: the policy engine looks the script up itself
            report_named_plan(self._telemetry, FastPathOutcome.ROUTINE)
            routine, minutes = named.routine, named.minutes
            say = _reply(routine, minutes, self._spoken, self._clock)
            return replace(_routine_run(routine.routine_id, minutes, say), sentence=True)

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, text=request.text, dry_run=request.dry_run
        )


def _routine_run(routine: RoutineId, minutes: int | None, say: str | None) -> Proposed:
    """What running `routine` proposes: the routine, named in `detail`, and its `say` once done.

    With a length of time `detail` says that too; without one it is what it always was.
    """
    detail: dict[str, JsonValue] = {"routine": routine}
    if minutes is not None:
        detail["for_minutes"] = minutes
    return Proposed(RoutineRun(routine, minutes), detail, say)


def _reply(routine: Routine, minutes: int | None, spoken: SpokenForms, clock: Clock) -> str | None:
    """What is said once `routine` ran: its `say`, or for `minutes` that of its `length`.

    Asked when the call is proposed on the snapshot it runs on, so an end is counted from the yes
    and not from the question. None for minutes the routine does not take: policy refuses them.
    """
    if minutes is None:
        return routine.say
    length = routine.length
    if length is None or not length.allows(minutes):
        return None
    now = clock.now()
    return length.reply(minutes, spoken.until(_after(now, minutes), now))


def _after(now: datetime, minutes: int) -> datetime:
    """`minutes` of real time after `now`: counted in UTC, as Home Assistant's timers count.

    A sum on the house's own clock is an hour off across the night the clocks change.
    """
    return now.astimezone(UTC) + timedelta(minutes=minutes)

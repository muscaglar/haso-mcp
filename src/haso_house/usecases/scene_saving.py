"""`save_scene`: keep how the lights of one area look now, under a name, once a person said yes.

What is kept is read, and what may be kept is decided, on the server's own mirror: the lights of
ONE area (the caller's room unless it names another) that the key may read, never a group, at
most the key-alone cap of them, each as Home Assistant reports it and every number inside the
owner's clamps. EVERY save asks first ("Shall I save the Lounge as date night?"), however the turn
began, through the soft-confirmation machinery of the actuation path: single use, bound to this
client, tool and arguments, to the lights and to what the question named. A tainted session is
refused. A name a routine is said by, or one a scene the caller may not see already has, is
`name_taken`: a key replaces only a scene it may see. Nothing in the house changes; the scene goes
to the server's own scenes file, and is recorded by its id, never by its name.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from haso_house.domain import (
    GROUP_PLATFORM,
    LIGHT_DOMAIN,
    MAX_SCENE_NAME_LENGTH,
    SAVED,
    ActuationRef,
    AgentScene,
    Area,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallContext,
    ChallengeBinding,
    ChallengeId,
    Client,
    ConfirmationKind,
    ConfirmationRound,
    Entity,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    HouseSnapshot,
    IdempotencyKey,
    NumericClamp,
    PendingConfirmation,
    PolicyHash,
    ReasonCode,
    Routine,
    RoutineNames,
    SaveSceneRequest,
    SceneId,
    SceneLight,
    SceneLimitError,
    SoftAnswer,
    ToolEnvelope,
    ToolOutcome,
    args_digest,
    is_scene_name,
    routine_key,
    save_question,
    say_too_many_lights,
    seen_light,
)
from haso_house.ports import (
    ChallengeBusyError,
    ChallengeError,
    HouseNotSyncedError,
    LogEvent,
    SceneStoreError,
    record_within,
)
from haso_house.usecases.actuation import ActuationDeps
from haso_house.usecases.agent_scenes import AgentScenes, SceneRuns
from haso_house.usecases.vocabulary import spoken_phrase

_SCENE_ID_PREFIX = "sc-"
"""So that no id begins with `-`, which a command line would read as an option."""


@dataclass(frozen=True, slots=True)
class _Draft:
    """What a save would keep now, the question that asks for it, and the lights it keeps."""

    scene: AgentScene
    replacing: AgentScene | None
    question: str
    light_ids: tuple[EntityId, ...]

    @property
    def asked(self) -> PolicyHash:
        """What the question named: the name, the area, and the scene a yes would replace."""
        replaced = None if self.replacing is None else self.replacing.scene_id
        named = {"name": self.scene.key, "area": self.scene.area, "replacing": replaced}
        return PolicyHash(args_digest(named))


class SceneService(SceneRuns):
    """Implements `SceneUseCase`: `run_scene` and the fast path's scenes, and `save_scene`.

    Saving asks, and on a yes keeps the area's lights as they are at that moment.
    """

    def __init__(
        self,
        deps: ActuationDeps,
        book: AgentScenes,
        *,
        routines: Iterable[Routine],
        clamps: Sequence[NumericClamp],
    ) -> None:
        """`routines` and `clamps` are policy.yaml's: names no scene takes, and numbers' bounds."""
        super().__init__(deps, book)
        self._deps = deps
        self._routines = RoutineNames.of(routines)
        self._clamps = tuple(clamps)

    async def save_scene(
        self, ctx: CallContext, request: SaveSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Ask first; once the person said yes, keep the lights as they are then."""
        deps = self._deps
        ctx = replace(ctx, tool=EntryPoint.SAVE_SCENE)
        started = deps.clock.monotonic()
        refusal = deps.guard.admit(ctx, charge=not confirmation.is_retry)
        if refusal is not None:
            return await deps.guard.conclude(ctx, refusal, started)
        tainted = deps.taint.observe(ctx.client.client_id, ctx.claims)
        if tainted:  # an injected "keep this" must not become a name a sentence later runs
            outcome: ToolOutcome = ToolEnvelope.because(ReasonCode.TAINTED_SESSION)
        else:
            outcome = await self._answer(ctx, request, confirmation)
        envelope = outcome.envelope if isinstance(outcome, PendingConfirmation) else outcome
        await deps.guard.conclude(ctx, envelope, started, tainted=tainted)
        return outcome

    async def _answer(
        self, ctx: CallContext, request: SaveSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        challenge_id = confirmation.challenge_id
        try:
            if challenge_id is None:
                return await self._ask(ctx, request, confirmation)
            with self._deps.telemetry.bound(challenge_id=challenge_id):
                return await self._confirmed(ctx, request, confirmation, challenge_id)
        except HouseNotSyncedError:
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)

    async def _ask(
        self, ctx: CallContext, request: SaveSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """The first round: say what would be kept, and ask. Nothing is kept yet."""
        deps = self._deps
        draft = self._draft(ctx.client, request, deps.house.snapshot())
        if isinstance(draft, ToolEnvelope):
            return draft
        if not confirmation.supported:
            return ToolEnvelope.because(ReasonCode.CONFIRMATION_UNSUPPORTED)
        if not deps.limiter.try_mint(ctx.client):
            return ToolEnvelope.because(ReasonCode.CHALLENGE_MINT_LIMITED)
        binding = ChallengeBinding(
            ctx.client.client_id,
            ctx.tool,
            request.digest,
            ConfirmationKind.SOFT,
            draft.light_ids,
            draft.asked,
            ctx.claims.session_id,
        )
        try:
            challenge = deps.challenges.issue(binding, draft.question)
        except ChallengeBusyError as busy:  # another session's question waits for the button
            deps.limiter.refund_mint(ctx.client)
            return ToolEnvelope.because(busy.reason)
        with deps.telemetry.bound(challenge_id=challenge.challenge_id):
            await self._record(ctx, AuditEvent.MINTED, challenge_id=challenge.challenge_id)
        return PendingConfirmation.of(challenge, deps.clock.now())

    async def _confirmed(
        self,
        ctx: CallContext,
        request: SaveSceneRequest,
        confirmation: ConfirmationRound,
        challenge_id: ChallengeId,
    ) -> ToolOutcome:
        """A later round: a yes keeps the lights as they are NOW; no answer asks once more."""
        deps, client = self._deps, ctx.client
        # A save takes no idempotency key. Its question, asked once, stands for one, so that the
        # same yes sent again can be told what became of the first.
        question = ActuationRef(ctx.request_id, IdempotencyKey(challenge_id), request.digest)
        try:
            challenge = deps.challenges.retry(
                challenge_id, client.client_id, ctx.tool, request.digest
            )
            if confirmation.answer is SoftAnswer.DECLINED:
                reason = ReasonCode.CONFIRMATION_DECLINED
                return await self._drop(ctx, challenge_id, reason, AuditEvent.DECLINED)
            if confirmation.answer is not SoftAnswer.ACCEPTED:
                return PendingConfirmation.of(challenge, deps.clock.now())
            changed = await self._changed_while_asked(ctx, challenge_id)
            if changed is not None:
                return changed
            deps.challenges.consume(challenge_id)
        except ChallengeError as error:
            charged = deps.guard.charge(ctx)  # no retry after all: it pays like any call
            if charged is not None:
                return charged
            await self._record(ctx, AuditEvent.REFUSED, error.reason, challenge_id)
            used_up = error.reason is ReasonCode.CHALLENGE_UNKNOWN
            say = deps.answers.told(client.client_id, question) if used_up else None
            return ToolEnvelope.because(error.reason, say=say)
        with deps.answers.underway(client.client_id, question):
            deps.limiter.refund_mint(client)  # the cap counts questions nobody said yes to
            await self._record(ctx, AuditEvent.CONSUMED, challenge_id=challenge_id)
            answer = await self._keep(ctx, request, challenge.binding)
            if answer.status is EnvelopeStatus.OK:
                deps.answers.keep_words(client.client_id, question, answer)
            return answer

    async def _changed_while_asked(
        self, ctx: CallContext, challenge_id: ChallengeId
    ) -> ToolEnvelope | None:
        """A key revoked, suspended or edited while the person thought keeps nothing."""
        current = self._deps.clients.get(ctx.client.client_id)
        if current is None or current.suspended:
            return await self._drop(ctx, challenge_id, ReasonCode.CLIENT_SUSPENDED)
        if current != ctx.client:
            return await self._drop(ctx, challenge_id, ReasonCode.POLICY_CHANGED)
        return None

    async def _keep(
        self, ctx: CallContext, request: SaveSceneRequest, binding: ChallengeBinding
    ) -> ToolEnvelope:
        """Read the lights again, and keep them, when they are the lights the yes was for."""
        draft = self._draft(ctx.client, request, self._deps.house.snapshot())
        if isinstance(draft, ToolEnvelope):
            return draft
        if draft.light_ids != binding.entity_ids or draft.asked != binding.policy_hash:
            return ToolEnvelope.because(ReasonCode.POLICY_CHANGED)
        try:
            replaced = await self._book.save(draft.scene)
        except SceneLimitError:  # the command line or another node got there first
            return ToolEnvelope.because(ReasonCode.TOO_MANY_SCENES)
        except SceneStoreError:  # logged by the book
            return ToolEnvelope.because(ReasonCode.STORE_UNAVAILABLE)
        self._deps.undo.not_undoable(ctx.client.client_id)  # "undo that" is no older light now
        scene, lights = draft.scene, len(draft.scene.lights)
        kept = scene if replaced is None else replace(scene, scene_id=replaced.scene_id)
        event = AuditEvent.SAVED if replaced is None else AuditEvent.REPLACED
        await self._record(
            ctx, event, scene_id=kept.scene_id, entity_ids=draft.light_ids, entity_count=lights
        )
        self._deps.telemetry.event(
            LogEvent.SCENES_SAVED, entity_count=lights, replaced=replaced is not None
        )
        detail = {"scene": scene.name, "lights": lights, "replaced": replaced is not None}
        return ToolEnvelope.ok(say=SAVED, detail=detail)

    def _draft(
        self, client: Client, request: SaveSceneRequest, snapshot: HouseSnapshot
    ) -> _Draft | ToolEnvelope:
        """What saving would keep on `snapshot`, or why nothing can be kept."""
        name = self._name(request)
        if isinstance(name, ToolEnvelope):
            return name
        area = _area(client, request.area, snapshot)
        lights = () if area is None else _lights_in(area, snapshot)
        readable = self._deps.policy.readable(client, lights, snapshot)
        if area is None or not readable:  # "not yours" and "not there" read alike
            return ToolEnvelope.because(ReasonCode.NO_MATCH)
        told = self._seen(client, readable, snapshot)
        if isinstance(told, ToolEnvelope):
            return told
        replacing = self._book.named(name)
        if replacing is not None and not self._book.replaceable(client, snapshot, replacing):
            return ToolEnvelope.because(ReasonCode.NAME_TAKEN)  # another room's: not this key's
        if replacing is None and len(self._book.scenes) >= self._book.most:
            return ToolEnvelope.because(ReasonCode.TOO_MANY_SCENES)
        scene = AgentScene(
            scene_id=SceneId(_SCENE_ID_PREFIX + self._deps.ids.new_id()),
            name=name,
            area=area.area_id,
            lights=tuple(light for _, light in told),
            saved_at=self._deps.clock.now(),
            saved_by=client.client_id,
        )
        question = save_question(area.name, name, replacing=replacing is not None)
        ids = tuple(sorted(entity.entity_id for entity, _ in told))
        return _Draft(scene, replacing, question, ids)

    def _name(self, request: SaveSceneRequest) -> str | ToolEnvelope:
        """The name as a phrase a person says, unless it is no such phrase or a routine's.

        ANY routine's, one the client's own list leaves out included: saved under its name, a
        scene would be put to everybody else who runs that routine, in the owner's own words.
        "Taken" is the answer for another room's scene too, so it does not say what has the name.
        """
        name = spoken_phrase(request.name)
        if name is None or len(name) > MAX_SCENE_NAME_LENGTH or not is_scene_name(name):
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        if routine_key(name) in self._routines.by_key:
            return ToolEnvelope.because(ReasonCode.NAME_TAKEN)
        return name

    def _seen(
        self, client: Client, readable: Sequence[Entity], snapshot: HouseSnapshot
    ) -> list[tuple[Entity, SceneLight]] | ToolEnvelope:
        """How each light looks, inside the clamps; never more lights than a key moves alone."""
        caps = self._deps.limits.lowered_to(client.key_alone.max_entities)
        most = caps.key_alone_max_entities
        if len(readable) > most:
            say, detail = say_too_many_lights(most), {"limit": most}
            return ToolEnvelope.because(ReasonCode.TOO_MANY_TARGETS, say=say, detail=detail)
        seen = [seen_light(e, snapshot.state(e.entity_id), self._clamps) for e in readable]
        told = [(entity, light) for entity, light in zip(readable, seen, strict=True) if light]
        if not told:  # not one of them says how it looks: unavailable, every one
            return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
        return told

    async def _drop(
        self,
        ctx: CallContext,
        challenge_id: ChallengeId,
        reason: ReasonCode,
        event: AuditEvent = AuditEvent.REFUSED,
    ) -> ToolEnvelope:
        """Cancel the question, put that on the trail, and answer why. Nothing was kept."""
        self._deps.challenges.cancel(challenge_id)
        await self._record(ctx, event, reason, challenge_id)
        return ToolEnvelope.because(reason)

    async def _record(
        self,
        ctx: CallContext,
        event: AuditEvent,
        reason: ReasonCode | None = None,
        challenge_id: ChallengeId | None = None,
        *,
        scene_id: SceneId | None = None,
        entity_ids: tuple[EntityId, ...] = (),
        entity_count: int | None = None,
    ) -> None:
        """One record of this call, after the fact: a lost one is reported, the answer stands."""
        deps = self._deps
        record = AuditRecord(
            at=deps.clock.now(),
            kind=AuditKind.CHALLENGE if scene_id is None else AuditKind.SCENE,
            event=event,
            request_id=ctx.request_id,
            client_id=ctx.client.client_id,
            client_kind=ctx.client.kind,
            session_id=ctx.claims.session_id,
            tool=ctx.tool,
            reason=reason,
            challenge_id=challenge_id,
            scene_id=scene_id,
            entity_ids=entity_ids,
            entity_count=entity_count,
        )
        await record_within(deps.audit, record, deps.clock, deps.telemetry)


def _area(client: Client, written: str | None, snapshot: HouseSnapshot) -> Area | None:
    """The ONE area a save is about: the caller's own, from its key, unless it names another."""
    if written is None:
        area_id = client.area
    else:
        called = snapshot.areas_called(written)
        area_id = next(iter(called)) if len(called) == 1 else None
    return None if area_id is None else snapshot.areas.get(area_id)


def _lights_in(area: Area, snapshot: HouseSnapshot) -> tuple[Entity, ...]:
    """The area's lights, by entity id; never a group, whose members stand there themselves."""
    return tuple(
        entity
        for entity in snapshot.entities_in(area.area_id)
        if entity.domain == LIGHT_DOMAIN and entity.ref.platform != GROUP_PLATFORM
    )

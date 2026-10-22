"""Agent scenes in use: the scenes in force, who may see one, and running one as `act`.

`AgentScenes` holds what the scenes file said when it was last read and what this server wrote to
it; a read never waits for the disk. A scene is SEEN by a client, in the description of
`run_scene`, its vocabulary and on the fast path, when that client may read every light the house
still has of it. Running one proposes `act` of each of its lights (`SceneRun`), and the actuation
path decides it as it decides `act`: scope, NEVER, clamps, colours, labels, caps and taint. Saving
one is `haso_house.usecases.scene_saving`, and it replaces a scene of its name only where the
client that saves may see that scene (`AgentScenes.replaceable`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from dataclasses import replace

from haso_house.domain import (
    LIGHT_DOMAIN,
    ActuationRef,
    AgentScene,
    CallContext,
    Client,
    ConfirmationRound,
    Entity,
    EntityAction,
    EntityRef,
    EntryPoint,
    HouseSnapshot,
    RecognitionSource,
    RunSceneRequest,
    SceneRun,
    ToolEnvelope,
    ToolOutcome,
    UtteranceRequest,
    say_lights_gone,
    scene_named,
)
from haso_house.ports import (
    AgentSceneStore,
    Clock,
    FastPathOutcome,
    FastPathRetry,
    HouseNotSyncedError,
    HouseView,
    LogEvent,
    MetricName,
    PolicyDecider,
    SceneStoreError,
    StoreOperation,
    Telemetry,
    ToolsCue,
    wait_at_most,
)
from haso_house.usecases.actuation import ActuationDeps, ActuationPipeline
from haso_house.usecases.answers import Proposed, nothing_there

SCENES_RELOAD_S = 5.0
"""How often the scenes file is looked at for a change, such as a scene the command line deleted."""

STORE_WAIT_S = 5.0
"""Longest wait for the scenes file: a dying disk must not hold a request, or the poll, for ever."""


class AgentScenes:
    """The scenes in force: what the file held when last read, and what this server wrote to it.

    `run`, a background service, reads the file at once and then whenever it changed, every
    `SCENES_RELOAD_S`: a scene deleted from the command line stops being named, and run, within
    seconds. A file that cannot be read leaves the scenes in hand as they were. Whatever changes
    the scenes cues every listening node to list its tools again, since `run_scene` names them.
    """

    def __init__(
        self,
        store: AgentSceneStore,
        policy: PolicyDecider,
        cue: ToolsCue,
        clock: Clock,
        telemetry: Telemetry,
        *,
        most: int,
    ) -> None:
        """`most` is policy.yaml's `agent_scenes.max_scenes`: how many scenes are ever kept."""
        self._store = store
        self._policy = policy
        self._cue = cue
        self._clock = clock
        self._telemetry = telemetry
        self.most = most
        self._scenes: tuple[AgentScene, ...] = ()
        self._fingerprint: str | None = None
        self._read_once = False
        self._failing = False
        self._turn = asyncio.Lock()

    @property
    def scenes(self) -> tuple[AgentScene, ...]:
        """Every scene in force, in the file's order."""
        return self._scenes

    def named(self, text: str) -> AgentScene | None:
        """The scene `text` names WHOLE, as a routine is named; whoever may see it or not."""
        return scene_named(self._scenes, text)

    def visible(
        self,
        client: Client,
        snapshot: HouseSnapshot,
        *,
        among: Sequence[AgentScene] | None = None,
        readable: Iterable[Entity] | None = None,
    ) -> tuple[AgentScene, ...]:
        """The scenes `client` may see: it may READ every light of one the house still has.

        A scene none of whose lights the house has any more is seen by nobody. `readable` is what
        the client may read, already filtered, when the caller has it; else policy is asked.
        """
        scenes = self._scenes if among is None else among
        index = refs_of(snapshot)
        found = {scene.scene_id: present_lights(scene, index) for scene in scenes}
        if readable is None:
            asked = {entity.entity_id: entity for lights in found.values() for entity in lights}
            readable = self._policy.readable(client, tuple(asked.values()), snapshot)
        ids = {entity.entity_id for entity in readable}
        return tuple(
            scene
            for scene in scenes
            if found[scene.scene_id]
            and all(entity.entity_id in ids for entity in found[scene.scene_id])
        )

    def replaceable(self, client: Client, snapshot: HouseSnapshot, scene: AgentScene) -> bool:
        """Whether a save by `client` may take the place of `scene`, the one of the same name.

        Only when `client` may see it, or when the house has none of its lights left (a scene that
        sets nothing, seen by nobody). A key never overwrites a scene it may not see, so it cannot
        take another room's scene away; it learns only that the name is taken.
        """
        if not present_lights(scene, refs_of(snapshot)):
            return True
        return bool(self.visible(client, snapshot, among=(scene,)))

    async def run(self) -> None:
        """Read the scenes file now and whenever it changed, until cancelled."""
        while True:
            await self.reload()
            await self._clock.sleep(SCENES_RELOAD_S)

    async def reload(self) -> None:
        """Read the file again if it changed. Never raises: a failure is logged once a streak."""
        async with self._turn:
            try:
                fingerprint = await self._bounded(StoreOperation.LOAD, self._store.fingerprint())
                if fingerprint == self._fingerprint:
                    self._failing = False  # it answered: a streak of failures is over
                    return
                scenes = await self._bounded(StoreOperation.LOAD, self._store.load())
            except SceneStoreError:
                return  # logged; the scenes in hand stay in force, and the next poll tries again
            self._fingerprint = fingerprint
            first, self._read_once = not self._read_once, True
            if first or scenes != self._scenes:
                self._telemetry.event(LogEvent.SCENES_LOADED, items=len(scenes))
            await self._install(scenes)

    async def save(self, scene: AgentScene) -> AgentScene | None:
        """Keep `scene` in place of the one of its name; return the scene it replaced.

        Raises:
            SceneLimitError: It is new, and `most` scenes are kept already.
            SceneStoreError: The file could not be written within `STORE_WAIT_S`; nothing was.
        """
        async with self._turn:
            saved = self._store.save(scene, self.most)
            scenes, replaced = await self._bounded(StoreOperation.PUT, saved, always=True)
            self._fingerprint = None  # the file is ours now: the next poll reads it once more
            await self._install(scenes)
        return replaced

    async def _install(self, scenes: tuple[AgentScene, ...]) -> None:
        """Put `scenes` in force; when that changes anything, every node lists its tools again."""
        self._failing = False
        if scenes != self._scenes:
            self._scenes = scenes
            await self._cue.tools_changed()

    async def _bounded[ResultT](
        self, operation: StoreOperation, work: Awaitable[ResultT], *, always: bool = False
    ) -> ResultT:
        """`work` within `STORE_WAIT_S`. A failure is `SceneStoreError`, and is logged.

        A poll that keeps failing says so once, when it starts to; a write says so every time.
        """
        try:
            return await wait_at_most(self._clock, work, STORE_WAIT_S)
        except (SceneStoreError, TimeoutError) as error:
            if always or not self._failing:
                kind = type(error).__name__
                self._telemetry.event(
                    LogEvent.SCENES_STORE_FAILED, operation=operation, error_type=kind
                )
            self._failing = self._failing or not always
            if isinstance(error, SceneStoreError):
                raise
            raise SceneStoreError("the scenes file did not answer in time") from error


def refs_of(snapshot: HouseSnapshot) -> Mapping[EntityRef, Entity]:
    """Every light by its rename-proof reference. One that two entities carry is left out."""
    seen: dict[EntityRef, Entity] = {}
    twice: set[EntityRef] = set()
    for entity in snapshot.entities.values():
        if entity.domain == LIGHT_DOMAIN:
            if entity.ref in seen:
                twice.add(entity.ref)
            seen[entity.ref] = entity
    return {ref: entity for ref, entity in seen.items() if ref not in twice}


def present_lights(scene: AgentScene, index: Mapping[EntityRef, Entity]) -> tuple[Entity, ...]:
    """The lights of `scene` the house still has, in the scene's order."""
    return tuple(entity for light in scene.lights if (entity := index.get(light.light)))


def scene_run(scene: AgentScene, snapshot: HouseSnapshot) -> tuple[SceneRun | None, int]:
    """What running `scene` proposes on `snapshot`, and how many of its lights the house lost.

    Each light the house still has is one part: `act` of that one light, as it was kept. None
    when the house has none of them any more.
    """
    index = refs_of(snapshot)
    parts = tuple(
        EntityAction(light.kind, (entity,), look=light.look)
        for light in scene.lights
        if (entity := index.get(light.light)) is not None
    )
    run = SceneRun(scene.scene_id, parts) if parts else None
    return run, len(scene.lights) - len(parts)


class SceneRuns:
    """`run_scene`, and a sentence that names a scene the speaker may see, on the fast path."""

    def __init__(self, deps: ActuationDeps, book: AgentScenes) -> None:
        self._pipeline = ActuationPipeline(deps)
        self._house: HouseView = deps.house
        self._telemetry = deps.telemetry
        self._book = book

    @property
    def book(self) -> AgentScenes:
        """The scenes in force, which this service runs; `book.run` is its background service."""
        return self._book

    async def run_scene(
        self, ctx: CallContext, request: RunSceneRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Set each light of the named scene as it was kept: `act` on each light, under policy.

        An unknown scene, and one whose lights are out of the caller's reach, are both
        `miss / no_match`: "not yours" reads as "not there".
        """
        ctx = replace(ctx, tool=EntryPoint.RUN_SCENE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            scene = self._book.named(request.scene)
            return nothing_there(ctx.tool) if scene is None else _proposed(scene, snapshot, ctx)

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, dry_run=request.dry_run
        )

    def spoken(self, text: str, client: Client) -> AgentScene | None:
        """The scene a sentence names WHOLE, when `client` may see it; None otherwise.

        Any other sentence, and one that names a scene the client may not see, goes on to Home
        Assistant's recogniser as every sentence does: another room's scene takes nothing away.
        """
        if self._book.named(text) is None:
            return None
        try:
            snapshot = self._house.snapshot()
        except HouseNotSyncedError:
            return None  # what follows answers that the house is not synced
        return self.spoken_on(text, client, snapshot)

    def spoken_on(self, text: str, client: Client, snapshot: HouseSnapshot) -> AgentScene | None:
        """`spoken` on the snapshot given: `policy_explain` asks as the fast path would."""
        scene = self._book.named(text)
        if scene is None:
            return None
        return next(iter(self._book.visible(client, snapshot, among=(scene,))), None)

    async def run_spoken(
        self,
        scene: AgentScene,
        ctx: CallContext,
        request: UtteranceRequest,
        confirmation: ConfirmationRound,
    ) -> ToolOutcome:
        """A sentence named `scene`: it is planned as that scene's run, with no model in between.

        The call stays `handle_utterance`'s, from admission to its audit records, so it is decided
        as a sentence the house planned (after a wake word a tainted session does not refuse it)
        and every miss is the same silent `not_recognised`. Its words are kept nowhere: the
        sentence is the scene's name, somebody's words, and the DECISION record names its id.
        """
        ctx = replace(ctx, tool=EntryPoint.HANDLE_UTTERANCE)
        ref = ActuationRef(ctx.request_id, request.idempotency_key, request.digest)

        async def propose(snapshot: HouseSnapshot) -> Proposed | ToolEnvelope:
            _report_scene(self._telemetry)
            named = self._book.named(scene.name)  # it may have been deleted since
            return nothing_there(ctx.tool) if named is None else _proposed(named, snapshot, ctx)

        return await self._pipeline.decide_and_act(
            ctx, ref, propose, confirmation, dry_run=request.dry_run
        )

    def names_for(self, client: Client) -> tuple[str, ...]:
        """The names of the scenes `client` may see; none while the house is not synced."""
        try:
            snapshot = self._house.snapshot()
        except HouseNotSyncedError:
            return ()
        return tuple(scene.name for scene in self._book.visible(client, snapshot))


def _proposed(
    scene: AgentScene, snapshot: HouseSnapshot, ctx: CallContext
) -> Proposed | ToolEnvelope:
    """What running `scene` proposes; a run that found lights gone says how many, once done."""
    run, gone = scene_run(scene, snapshot)
    if run is None:
        return nothing_there(ctx.tool)
    detail = {"scene": scene.name, **({"gone": gone} if gone else {})}
    return Proposed(run, detail, say_lights_gone(gone) if gone else None)


def _report_scene(telemetry: Telemetry) -> None:
    """`fast_path.planned` for a sentence that named a scene. Which one is not said."""
    telemetry.event(
        LogEvent.FAST_PATH_PLANNED,
        outcome=FastPathOutcome.SCENE,
        source=RecognitionSource.NONE,  # Home Assistant was not asked
        intent=None,
        candidates=0,
        kept=0,
        retry=FastPathRetry.NOT_ASKED,
    )
    telemetry.count(MetricName.FAST_PATH, outcome=FastPathOutcome.SCENE)

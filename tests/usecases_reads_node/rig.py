"""What every test here starts from: the three services standing on doubles, at Elm Cottage.

The scripted policy hides what `out_of_reach` names. WHICH entities a key may read is the policy
engine's business and is tested there; these tests show that the services honour the answer.
At the end, two recorder doubles: canned answers, and no answer at all.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass

from haso_house.domain import (
    SPOKEN_OFF,
    ActionKind,
    AnnouncementDraft,
    CallContext,
    Client,
    ClientId,
    Entity,
    EntityId,
    EntryPoint,
    FindRequest,
    FindResult,
    HaConnectionId,
    HouseSnapshot,
    NumericSummary,
    OutboxAck,
    OutboxItem,
    RecorderWindow,
    Resolution,
    SpokenForms,
    StateSample,
    TargetSelector,
)
from haso_house.ports import RecorderReader, TelemetryValue
from haso_house.testing import (
    Elm,
    FakeClock,
    FakeHaLink,
    FakeHouse,
    InMemoryAnnouncementQueue,
    InMemoryAuditSink,
    OpenLimiter,
    RecordingCallGuard,
    RecordingOutboxCue,
    RecordingTaintLedger,
    RecordingTelemetry,
    ScriptedPolicy,
    SequentialIdSource,
    SimpleLookup,
    StaticClientDirectory,
    StaticHouseView,
    UncheckedHa,
    call_context,
    elm_clients,
    elm_cottage,
    elm_policy,
    kitchen_node,
)
from haso_house.usecases import AnnouncementPull, AnnouncementService, ReadService, Vocabulary

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
PERSONA = "Speak plainly and briefly, as a good neighbour would."
QUIRKS = "The porch light takes a few seconds to answer."
READ_TIMEOUT_S = 3.0
"""What the recorder double gives the link, like the real voice facade."""

_HIDDEN_DOMAINS = frozenset({"lock", "camera", "device_tracker", "person", "alarm_control_panel"})
_HIDDEN_AREAS = frozenset({"study", "bedroom"})


def out_of_reach(snapshot: HouseSnapshot) -> set[EntityId]:
    """What the scripted policy hides from the kitchen node: NEVER entities and far-away rooms."""
    hidden = {
        entity.entity_id
        for entity in snapshot.entities.values()
        if entity.domain in _HIDDEN_DOMAINS or entity.area_id in _HIDDEN_AREAS
    }
    return hidden | {Elm.door_release}


def snapshot_of(house: FakeHouse, clock: FakeClock) -> HouseSnapshot:
    """The house as the mirror would hold it right now."""
    registries = house.registries()
    return HouseSnapshot.build(
        entities=registries.entities,
        areas=registries.areas,
        states=house.states(),
        synced_at=clock.now(),
        connection_id=HaConnectionId("fake-connection-1"),
    )


class SpyLookup(SimpleLookup):
    """The simple lookup, remembering what it was handed.

    Attributes:
        searched: The ids of `searchable`, for every `find`.
        resolved: Every selector it was asked to resolve.
    """

    def __init__(self) -> None:
        self.searched: list[tuple[EntityId, ...]] = []
        self.resolved: list[TargetSelector] = []

    def resolve(
        self,
        selector: TargetSelector,
        client: Client,
        snapshot: HouseSnapshot,
        *,
        kind: ActionKind | None = None,
    ) -> Resolution:
        self.resolved.append(selector)
        return super().resolve(selector, client, snapshot, kind=kind)

    def find(
        self,
        request: FindRequest,
        client: Client,
        searchable: Sequence[Entity],
        snapshot: HouseSnapshot,
    ) -> FindResult:
        self.searched.append(tuple(entity.entity_id for entity in searchable))
        return super().find(request, client, searchable, snapshot)


@dataclass(slots=True)
class ReadRig:
    """A read service and the doubles it stands on.

    The vocabulary says Elm Cottage's routines and audited scenes, and counts what each client
    ran from `audit`, which holds nothing until a test records something there.
    """

    service: ReadService
    guard: RecordingCallGuard
    view: StaticHouseView
    lookup: SpyLookup
    policy: ScriptedPolicy
    house: FakeHouse
    link: FakeHaLink
    clock: FakeClock
    telemetry: RecordingTelemetry
    recorder: RecorderReader
    audit: InMemoryAuditSink
    vocabulary: Vocabulary

    def sync(self) -> HouseSnapshot:
        """Take a new picture of the house, as a resync would, and hide what is out of reach."""
        snapshot = snapshot_of(self.house, self.clock)
        self.view.replace(snapshot)
        self.policy.unreadable = out_of_reach(snapshot)
        return snapshot


def build_read_rig(
    recorder: RecorderReader | None = None,
    audit: InMemoryAuditSink | None = None,
    spoken: SpokenForms = SPOKEN_OFF,
) -> ReadRig:
    """Build a read service over Elm Cottage.

    `recorder` replaces the one over the fake link, `audit` the empty trail the vocabulary counts,
    `spoken` the words beside a row's values (none, unless a test is about them).
    """
    clock = FakeClock()
    house = elm_cottage(clock)
    link = FakeHaLink(house, clock)
    guard, view, lookup, policy = (
        RecordingCallGuard(),
        StaticHouseView(None),
        SpyLookup(),
        ScriptedPolicy(),
    )
    telemetry = RecordingTelemetry()
    reader = UncheckedHa(link, timeout_s=READ_TIMEOUT_S) if recorder is None else recorder
    audit = InMemoryAuditSink() if audit is None else audit
    elm = elm_policy()
    vocabulary = Vocabulary(audit, clock, routines=elm.routines, scenes=elm.audited_scenes)
    service = ReadService(
        guard, view, lookup, policy, reader, clock, telemetry,
        persona=PERSONA, quirks=QUIRKS, vocabulary=vocabulary, spoken=spoken,
    )  # fmt: skip
    rig = ReadRig(
        service, guard, view, lookup, policy, house, link, clock, telemetry, reader, audit,
        vocabulary,
    )  # fmt: skip
    rig.sync()
    return rig


class _Gate:
    """Something a double waits at while a test holds it shut; it counts who gave up waiting."""

    def __init__(self) -> None:
        self.shut = False
        self.abandoned = 0

    async def pass_through(self) -> None:
        if not self.shut:
            return
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.abandoned += 1
            raise


class HeldQueue(InMemoryAnnouncementQueue):
    """An in-memory queue whose every operation hangs while `gate.shut`: a disk that is stuck."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock, SequentialIdSource("item"))
        self.gate = _Gate()

    async def enqueue(self, draft: AnnouncementDraft) -> OutboxItem:
        await self.gate.pass_through()
        return await super().enqueue(draft)

    async def read(self, uri: str, reader: ClientId) -> tuple[OutboxItem, ...]:
        await self.gate.pass_through()
        return await super().read(uri, reader)

    async def acknowledge(self, reader: ClientId, ack: OutboxAck) -> OutboxItem | None:
        await self.gate.pass_through()
        return await super().acknowledge(reader, ack)


class HeldCue(RecordingOutboxCue):
    """A cue that hangs while `gate.shut`: a node whose connection is wedged."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = _Gate()

    async def cue(self, outbox_uri: str) -> None:
        await self.gate.pass_through()
        await super().cue(outbox_uri)


@dataclass(slots=True)
class NodeRig:
    """The announcement service (handshake, outbox), the pull that fills it, and their doubles.

    The pull watches Elm Cottage through the fake link: `say` sets the house notice helper.
    """

    announcements: AnnouncementService
    pull: AnnouncementPull
    guard: RecordingCallGuard
    clients: StaticClientDirectory
    queue: InMemoryAnnouncementQueue
    cue: RecordingOutboxCue
    taint: RecordingTaintLedger
    audit: InMemoryAuditSink
    policy: ScriptedPolicy
    clock: FakeClock
    telemetry: RecordingTelemetry
    house: FakeHouse
    view: StaticHouseView
    limiter: OpenLimiter

    async def say(self, text: str, helper: EntityId = Elm.house_notice) -> None:
        """Set a text helper as an automation would, and let the pull take it in."""
        self.house.set_state(helper, text)
        await self.drain()

    async def drain(self, changes: int = 1) -> None:
        """Give the pull the turns it needs for `changes` changes, each told to two nodes."""
        for _ in range(8 * changes):
            await self.clock.settle()

    async def waiting(self, client_id: ClientId = KITCHEN) -> list[OutboxItem]:
        """What a node would be handed right now."""
        return list(await self.queue.read(self.queue.uri_for(client_id), client_id))


def build_node_rig(
    *,
    guard: RecordingCallGuard | None = None,
    queue: InMemoryAnnouncementQueue | None = None,
    cue: RecordingOutboxCue | None = None,
    taint: RecordingTaintLedger | None = None,
    audit: InMemoryAuditSink | None = None,
    clock: FakeClock | None = None,
) -> NodeRig:
    """Build the service on doubles; pass a double in to replace the default one."""
    clock = FakeClock() if clock is None else clock
    ids = SequentialIdSource("item")
    guard = RecordingCallGuard() if guard is None else guard
    queue = InMemoryAnnouncementQueue(clock, ids) if queue is None else queue
    cue = RecordingOutboxCue() if cue is None else cue
    audit = InMemoryAuditSink() if audit is None else audit
    clients = StaticClientDirectory(elm_clients(), clock)
    taint = RecordingTaintLedger() if taint is None else taint
    policy, telemetry = ScriptedPolicy(serial=7), RecordingTelemetry()
    announcements = AnnouncementService(guard, policy, queue, taint, audit, clock, telemetry)
    house = elm_cottage(clock)
    view, limiter = StaticHouseView(snapshot_of(house, clock)), OpenLimiter()
    feed = UncheckedHa(FakeHaLink(house, clock))
    pull = AnnouncementPull(feed, view, clients, limiter, queue, cue, audit, clock, telemetry)
    return NodeRig(
        announcements, pull, guard, clients, queue, cue, taint, audit, policy, clock, telemetry,
        house, view, limiter,
    )  # fmt: skip


def as_kitchen(tool: EntryPoint) -> CallContext:
    """The kitchen node calling `tool`, in a clean turn."""
    return call_context(kitchen_node(), tool)


def everything_emitted(telemetry: RecordingTelemetry) -> str:
    """Every name, field, attribute, label and context value that was emitted, as one text."""
    parts: list[TelemetryValue] = []
    for event in telemetry.events:
        parts += [event.event.value, *event.fields.values(), *event.context.values()]
    for span in telemetry.spans:
        parts += [span.name.value, *span.attributes.values(), *span.context.values()]
    for metric in telemetry.metrics:
        parts += [metric.metric.value, *metric.labels.values()]
    return "\n".join(repr(part) for part in parts)


async def finish(clock: FakeClock, work: asyncio.Task[object], seconds: float) -> None:
    """Let `seconds` of virtual time pass while `work` runs; it must be done afterwards."""
    await clock.advance(seconds)
    assert work.done(), "the call is still waiting: a wait is missing its time limit"


class CannedRecorder:
    """A `RecorderReader` that answers what it was given and remembers the windows it was asked."""

    def __init__(
        self, history: tuple[StateSample, ...] = (), statistics: tuple[NumericSummary, ...] = ()
    ) -> None:
        self._history = history
        self._statistics = statistics
        self.windows: list[RecorderWindow] = []

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        self.windows.append(window)
        return self._history

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        self.windows.append(window)
        return self._statistics


class HungRecorder:
    """A `RecorderReader` that never answers, and notices when its caller gives up on it."""

    def __init__(self) -> None:
        self.cancelled = 0

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        await self._hang()
        return ()

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        await self._hang()
        return ()

    async def _hang(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


@contextlib.asynccontextmanager
async def pulling(rig: NodeRig) -> AsyncGenerator[asyncio.Task[None]]:
    """Run the rig's announcement pull for the length of the block, as the lifespan does."""
    task = asyncio.create_task(rig.pull.run())
    await rig.clock.settle()
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@contextlib.asynccontextmanager
async def counting(rig: ReadRig) -> AsyncGenerator[asyncio.Task[None]]:
    """Run the vocabulary's count of the trail for the length of the block, as the lifespan does.

    Without it no use is ever counted: a read orders by the counts in hand and never counts.
    """
    task = asyncio.create_task(rig.vocabulary.run())
    await rig.clock.settle()
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

"""The rigs: a challenge book, the kitchen node with its confirm button, a watcher, and doubles."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain import (
    ArgsDigest,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    Client,
    ClientId,
    ConfirmationKind,
    DebouncedPress,
    EntityId,
    EntityState,
    EntryPoint,
    EventOrigin,
    Evidence,
    EvidenceKind,
    HaConnectionId,
    HouseSnapshot,
    PolicyHash,
    SessionId,
    StateChanged,
)
from haso_house.ports import EvidenceInbox, Unsubscribe, WitnessFeed, WitnessSource
from haso_house.testing import (
    KITCHEN_BUTTON,
    Elm,
    FakeClock,
    FakeHaLink,
    FakeHouse,
    RecordingTelemetry,
    SequentialIdSource,
    StaticClientDirectory,
    StaticHouseView,
    UncheckedHa,
    elm_clients,
    elm_cottage,
)
from haso_house.witness import EntityEdgeWitness, WitnessWatcher

# ------------------------------------------------------------------------------------------------
# The stage these tests play on: Elm Cottage's kitchen node, its confirm button, a challenge book.
#
# Everything is built from the shared doubles in `haso_house.testing`; this module only arranges
# them, so that a test states what it cares about and nothing else.
# ------------------------------------------------------------------------------------------------

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
DIGEST = ArgsDigest("digest-1")
SESSION = SessionId("kitchen-s1")
PROMPT = "Press the kitchen button and I will open the lounge blind."
SETTLE_S = 2.0
"""How long these tests let a button rest: the CONTRACT's debounce, whatever the code says."""


def binding(
    kind: ConfirmationKind = ConfirmationKind.WITNESS,
    client_id: ClientId = KITCHEN,
    *,
    tool: EntryPoint = EntryPoint.ACT,
    digest: ArgsDigest = DIGEST,
    session: SessionId | None = SESSION,
) -> ChallengeBinding:
    """What a request to open the lounge blind is bound to, asked in one kitchen conversation."""
    return ChallengeBinding(
        client_id, tool, digest, kind, (Elm.lounge_blind,), PolicyHash("hash-1"), session
    )


def retried(book: ChallengeBook, challenge_id: ChallengeId) -> Challenge:
    """The kitchen node's retry of its own request to open the lounge blind."""
    return book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)


def consumed(book: ChallengeBook, challenge_id: ChallengeId) -> Challenge:
    """The challenge the book closed for good."""
    return book.consume(challenge_id).challenge


RETRY_OR_CONSUME = [pytest.param(retried, id="a-retry"), pytest.param(consumed, id="consuming")]
"""The two calls a client's late answer arrives through: a deadline binds both alike."""


def press_seen(at: datetime, client_id: ClientId = KITCHEN) -> Evidence:
    """What the witness hands in after a genuine press of the kitchen button at `at`."""
    return Evidence(
        EvidenceKind.ENTITY_EDGE,
        client_id,
        KITCHEN_BUTTON,
        Elm.kitchen_button,
        at,
        EventOrigin.LOCAL,
    )


def snapshot_of(house: FakeHouse, clock: FakeClock) -> HouseSnapshot:
    """The house as the registry mirror would show it right now (after a rename, say)."""
    registries = house.registries()
    return HouseSnapshot.build(
        entities=registries.entities,
        areas=registries.areas,
        states=house.states(),
        synced_at=clock.now(),
        connection_id=HaConnectionId("fake-connection-1"),
    )


@dataclass(frozen=True, slots=True)
class Desk:
    """A challenge book with the doubles it was built from."""

    book: ChallengeBook
    clock: FakeClock
    telemetry: RecordingTelemetry


def open_book(*, ttl_s: float = 45.0, clock: FakeClock | None = None) -> Desk:
    """A fresh book on a fake clock whose ids read `challenge-1`, `challenge-2`, ..."""
    clock = clock or FakeClock()
    telemetry = RecordingTelemetry()
    ids = SequentialIdSource("challenge")
    return Desk(ChallengeBook(clock, ids, telemetry, ttl_s=ttl_s), clock, telemetry)


async def finished[ResultT](task: asyncio.Future[ResultT]) -> ResultT:
    """The result of a task that must be done by now.

    A regression that leaves it waiting fails the test here, instead of hanging the whole run
    on a clock nobody advances any more.
    """
    if not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail("still waiting, although everything it was waiting for has happened")
    return task.result()


async def answer_at_once(
    book: ChallengeBook, clock: FakeClock, challenge_id: ChallengeId, timeout_s: float = 10.0
) -> bool:
    """The answer of a long-poll that must not need time to pass. Never await the book directly."""
    waiting = asyncio.ensure_future(book.wait_for_evidence(challenge_id, timeout_s))
    await clock.settle()
    return await finished(waiting)


@dataclass(frozen=True, slots=True)
class Kitchen:
    """Elm Cottage behind a fake link, and an entity-edge witness watching it."""

    clock: FakeClock
    house: FakeHouse
    link: FakeHaLink
    feed: UncheckedHa
    telemetry: RecordingTelemetry
    witness: EntityEdgeWitness
    clients: tuple[Client, ...]

    def snapshot(self) -> HouseSnapshot:
        """The house as it is now."""
        return snapshot_of(self.house, self.clock)

    async def let_the_button_settle(self) -> None:
        """Let the button rest in `off` for as long as the debounce asks."""
        await self.clock.advance(SETTLE_S)


def kitchen() -> Kitchen:
    """Elm Cottage with everything off, and the kitchen node's button just added (NOT settled).

    The witness is built as the composition root builds it, with no settle time of its own, so
    that every rule test runs against the production default.
    """
    clock = FakeClock()
    house = elm_cottage(clock)
    link = FakeHaLink(house, clock)
    feed = UncheckedHa(link)
    telemetry = RecordingTelemetry()
    witness = EntityEdgeWitness(feed, telemetry)
    clients = tuple(entry.client for entry in elm_clients().entries)
    return Kitchen(clock, house, link, feed, telemetry, witness, clients)


@dataclass(frozen=True, slots=True)
class Watch:
    """A witness watcher over the kitchen, with the mirror and the client list it reads."""

    room: Kitchen
    view: StaticHouseView
    directory: StaticClientDirectory
    watcher: WitnessWatcher

    def resync(self) -> None:
        """Let the mirror catch up with the house, as a resync after a registry change does."""
        self.view.replace(self.room.snapshot())


def watch_over(
    room: Kitchen,
    inbox: EvidenceInbox,
    *,
    sources: Sequence[WitnessSource] | None = None,
    feed: WitnessFeed | None = None,
) -> Watch:
    """A watcher over `room` that offers to `inbox`; by default its one source is the real one."""
    view = StaticHouseView(room.snapshot())
    directory = StaticClientDirectory(elm_clients(), room.clock)
    watcher = WitnessWatcher(
        feed or room.feed,
        [room.witness] if sources is None else sources,
        inbox,
        directory,
        view,
        room.telemetry,
    )
    return Watch(room, view, directory, watcher)


@contextlib.asynccontextmanager
async def running(watch: Watch) -> AsyncGenerator[asyncio.Task[None]]:
    """Run the watcher for the length of the block, as the composition root's task group does."""
    task = asyncio.ensure_future(watch.watcher.run())
    await watch.room.clock.settle()
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ------------------------------------------------------------------------------------------------
# The few doubles only these tests need; everything else comes from `haso_house.testing`.
# ------------------------------------------------------------------------------------------------


class SteppedClock(FakeClock):
    """A fake clock whose WALL time can be stepped, as NTP steps a host with no real-time clock.

    Monotonic time and sleepers are untouched by a step: only `now()` jumps.
    """

    def __init__(self) -> None:
        super().__init__()
        self._step = timedelta()

    def now(self) -> datetime:
        return super().now() + self._step

    def step_wall_clock(self, seconds: float) -> None:
        """Jump the wall clock by `seconds`; negative steps it back."""
        self._step += timedelta(seconds=seconds)


class OfferOnlyInbox:
    """All the watcher may hold of the challenge ledger: what it saw goes in, nothing comes out."""

    def __init__(self) -> None:
        self.offered: list[Evidence] = []
        self.too_soon: list[DebouncedPress] = []

    def offer(self, evidence: Evidence) -> bool:
        self.offered.append(evidence)
        return True

    def debounced(self, press: DebouncedPress) -> None:
        self.too_soon.append(press)


class BrokenSource:
    """A witness source with a bug: it raises on everything it is shown."""

    @property
    def kind(self) -> EvidenceKind:
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        raise RuntimeError("a bug in a witness source")


class CountingFeed:
    """A `WitnessFeed` that knows how many listeners are subscribed through it right now."""

    def __init__(self, inner: WitnessFeed) -> None:
        self._inner = inner
        self.listeners = 0

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        stop = self._inner.watch(listener)
        self.listeners += 1

        def unsubscribe() -> None:
            self.listeners -= 1
            stop()

        return unsubscribe

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        return await self._inner.current_state(entity_id)

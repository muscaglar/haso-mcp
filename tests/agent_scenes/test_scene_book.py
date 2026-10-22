"""The scenes in force: read when the server starts and whenever the file changed, never by a read.

Whatever changes the scenes cues the listening nodes to list their tools again; a file that cannot
be read keeps the scenes in hand, and says so once a streak; a store that hangs costs 5 seconds.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest

from haso_house.domain import (
    AgentScene,
    AreaId,
    ClientId,
    EntityRef,
    SceneId,
    SceneLight,
)
from haso_house.ports import LogEvent, SceneStoreError, StoreOperation
from haso_house.testing import (
    ELM_EPOCH,
    FakeClock,
    InMemorySceneStore,
    RecordingOutboxCue,
    RecordingTelemetry,
    ScriptedPolicy,
)
from haso_house.usecases import SCENES_RELOAD_S, AgentScenes

LAMP = EntityRef("light", "hue", "elm-lounge-lamp")


def scene(name: str = "date night", scene_id: str = "sc-1") -> AgentScene:
    lights = (SceneLight(LAMP, on=True),)
    return AgentScene(
        SceneId(scene_id), name, AreaId("lounge"), lights, ELM_EPOCH, ClientId("lounge-node")
    )


@dataclass(slots=True)
class Book:
    store: InMemorySceneStore = field(default_factory=InMemorySceneStore)
    clock: FakeClock = field(default_factory=FakeClock)
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    cue: RecordingOutboxCue = field(default_factory=RecordingOutboxCue)
    book: AgentScenes = field(init=False)

    def __post_init__(self) -> None:
        self.book = AgentScenes(
            self.store, ScriptedPolicy(), self.cue, self.clock, self.telemetry, most=3
        )

    def loaded(self) -> list[object]:
        return [
            event.fields["items"] for event in self.telemetry.events_named(LogEvent.SCENES_LOADED)
        ]

    def failures(self) -> list[tuple[object, object]]:
        failed = self.telemetry.events_named(LogEvent.SCENES_STORE_FAILED)
        return [(event.fields["operation"], event.fields["error_type"]) for event in failed]


@asynccontextmanager
async def running(book: Book) -> AsyncGenerator[Book]:
    task = asyncio.ensure_future(book.book.run())
    try:
        await book.clock.settle()
        yield book
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_file_is_read_at_once_and_then_only_when_it_changed() -> None:
    async with running(Book(InMemorySceneStore([scene()]))) as kept:
        assert kept.book.scenes == (scene(),)
        await kept.clock.advance(SCENES_RELOAD_S * 3)
        assert kept.loaded() == [1], "an unchanged file is not read again"

        kept.store.edit(())  # `haso-mcp scenes delete`
        await kept.clock.advance(SCENES_RELOAD_S)

        assert kept.book.scenes == ()
        assert kept.loaded() == [1, 0]
        assert kept.cue.tools_cues == 2, "every node lists its tools again, each time"


async def test_the_servers_own_save_is_in_force_at_once_and_cues_the_nodes() -> None:
    async with running(Book()) as kept:
        replaced = await kept.book.save(scene())
        again = await kept.book.save(scene("Date Night", "sc-9"))

        assert replaced is None
        assert again == scene()
        assert kept.book.named("DATE NIGHT") == scene("Date Night", "sc-1")
        assert kept.cue.tools_cues == 2
        await kept.clock.advance(SCENES_RELOAD_S)
        assert kept.loaded() == [0], "its own write read back changes nothing: no second line"


async def test_a_file_that_cannot_be_read_keeps_the_scenes_in_hand_and_says_so_once() -> None:
    async with running(Book(InMemorySceneStore([scene()]))) as kept:
        kept.store.failing = True
        await kept.clock.advance(SCENES_RELOAD_S * 4)

        assert kept.book.scenes == (scene(),)
        assert kept.failures() == [(StoreOperation.LOAD, "SceneStoreError")]

        kept.store.failing = False
        kept.store.edit(())
        await kept.clock.advance(SCENES_RELOAD_S)
        kept.store.failing = True
        await kept.clock.advance(SCENES_RELOAD_S)

        assert kept.book.scenes == ()
        assert len(kept.failures()) == 2, "a new streak is said again"


async def test_a_file_that_answers_unchanged_ends_a_streak_of_failures() -> None:
    async with running(Book(InMemorySceneStore([scene()]))) as kept:
        kept.store.failing = True
        await kept.clock.advance(SCENES_RELOAD_S)
        kept.store.failing = False
        await kept.clock.advance(SCENES_RELOAD_S)  # the same file: nothing to read again
        kept.store.failing = True
        await kept.clock.advance(SCENES_RELOAD_S)

        assert len(kept.failures()) == 2


async def test_a_save_that_fails_says_so_every_time_and_keeps_nothing() -> None:
    async with running(Book()) as kept:
        kept.store.failing = True

        for _ in range(2):
            with pytest.raises(SceneStoreError):
                await kept.book.save(scene())

        assert kept.failures() == [(StoreOperation.PUT, "SceneStoreError")] * 2
        assert kept.book.scenes == ()
        assert kept.cue.tools_cues == 0


class _Hung(InMemorySceneStore):
    """A store whose disk never answers a load."""

    async def load(self) -> tuple[AgentScene, ...]:
        await asyncio.Event().wait()
        raise AssertionError("never")


async def test_a_store_that_never_answers_costs_five_seconds_and_no_scene() -> None:
    kept = Book(_Hung([scene()]))
    async with running(kept):
        await kept.clock.advance(5.0)

        assert kept.failures() == [(StoreOperation.LOAD, "TimeoutError")]
        assert kept.book.scenes == ()

"""The agent scenes file: whole or nothing, private, shared with the command line through a lock.

The rules a store keeps are the domain's (`saved_beside`, `without`), so they run here against the
file AND its double: where the double is kinder than the file, the tests that use it prove nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house import scene_store
from haso_house.domain import (
    AgentScene,
    AreaId,
    ClientId,
    EntityRef,
    LightLook,
    SceneId,
    SceneLight,
    SceneLimitError,
)
from haso_house.ports import AgentSceneStore, SceneStoreError
from haso_house.scene_store import SCENES_FILE, JsonSceneStore, delete_scene, read_scenes
from haso_house.testing import ELM_EPOCH, InMemorySceneStore

LAMP = EntityRef("light", "hue", "elm-lounge-lamp")
CEILING = EntityRef("light", "hue", "elm-lounge-ceiling")


def scene(name: str = "date night", scene_id: str = "sc-1") -> AgentScene:
    lights = (
        SceneLight(LAMP, True, LightLook(30.0, color=(255, 140, 0))),
        SceneLight(CEILING, False),
    )
    return AgentScene(
        SceneId(scene_id), name, AreaId("lounge"), lights, ELM_EPOCH, ClientId("lounge-node")
    )


@pytest.fixture(params=["file", "double"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> AgentSceneStore:
    if request.param == "file":
        return JsonSceneStore(tmp_path / SCENES_FILE)
    return InMemorySceneStore()


async def test_with_no_file_yet_there_are_no_scenes(store: AgentSceneStore) -> None:
    assert await store.load() == ()


async def test_a_scene_is_kept_and_one_of_its_name_replaced_in_place(
    store: AgentSceneStore,
) -> None:
    kept, none = await store.save(scene(), most=2)
    await store.save(scene("reading", "sc-2"), most=2)
    after, replaced = await store.save(scene("Date Night", "sc-9"), most=2)

    assert (kept, none) == ((scene(),), None)
    assert replaced == scene()
    assert [s.scene_id for s in after] == ["sc-1", "sc-2"], "the replaced scene keeps its id"
    assert await store.load() == after


async def test_no_new_scene_beyond_the_most_is_kept(store: AgentSceneStore) -> None:
    await store.save(scene(), most=1)

    with pytest.raises(SceneLimitError):
        await store.save(scene("reading", "sc-2"), most=1)
    assert await store.load() == (scene(),)


async def test_a_scene_is_deleted_by_its_id(store: AgentSceneStore) -> None:
    await store.save(scene(), most=2)
    await store.save(scene("reading", "sc-2"), most=2)

    left, gone = await store.delete(SceneId("sc-1"))
    same, nothing = await store.delete(SceneId("sc-7"))

    assert gone == scene()
    assert left == same == (scene("reading", "sc-2"),)
    assert nothing is None


async def test_every_write_moves_the_fingerprint(store: AgentSceneStore) -> None:
    before = await store.fingerprint()
    await store.save(scene(), most=2)
    saved = await store.fingerprint()
    await store.delete(SceneId("sc-1"))

    assert len({before, saved, await store.fingerprint()}) == 3
    assert await store.fingerprint() == await store.fingerprint()


# ---------------------------------------------------------------- the file itself


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
async def test_the_file_is_its_owners_alone_and_holds_what_the_contract_shows(
    tmp_path: Path,
) -> None:
    path = tmp_path / SCENES_FILE
    previous = os.umask(0)
    try:
        await JsonSceneStore(path).save(scene(), most=2)
    finally:
        os.umask(previous)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["format"] == 1
    assert written["scenes"][0]["name"] == "date night"
    assert not (tmp_path / f".{SCENES_FILE}.tmp").exists(), "renamed into place, not left beside"


async def test_a_file_that_is_no_scenes_file_is_read_by_nobody_and_never_written_over(
    tmp_path: Path,
) -> None:
    path = tmp_path / SCENES_FILE
    path.write_text('{"format": 1, "scenes": [{"name": "half of a scene', encoding="utf-8")
    store = JsonSceneStore(path)

    with pytest.raises(SceneStoreError) as on_load:
        await store.load()
    with pytest.raises(SceneStoreError):
        await store.save(scene(), most=2)
    with pytest.raises(SceneStoreError):
        read_scenes(path)

    assert "half of a scene" not in str(on_load.value)
    assert on_load.value.__cause__ is None
    assert "half of a scene" in path.read_text(encoding="utf-8"), "kept for whoever repairs it"


async def test_a_file_longer_than_any_scenes_file_is_refused_unread(tmp_path: Path) -> None:
    path = tmp_path / SCENES_FILE
    path.write_bytes(b" " * (scene_store.LONGEST_FILE + 1))

    with pytest.raises(SceneStoreError):
        await JsonSceneStore(path).load()


async def test_a_directory_that_cannot_be_written_keeps_nothing(tmp_path: Path) -> None:
    store = JsonSceneStore(tmp_path / "no-such-directory" / SCENES_FILE)

    assert await store.load() == ()
    assert await store.fingerprint() == "absent"
    with pytest.raises(SceneStoreError):
        await store.save(scene(), most=2)


async def test_a_scene_the_command_line_deleted_is_not_written_back_by_the_server(
    tmp_path: Path,
) -> None:
    path = tmp_path / SCENES_FILE
    server = JsonSceneStore(path)
    await server.save(scene("reading", "sc-2"), most=3)

    assert delete_scene(path, SceneId("sc-2")) == scene("reading", "sc-2")
    kept, _ = await server.save(scene(), most=3)

    assert kept == (scene(),)
    assert read_scenes(path) == (scene(),)


class _Flock:
    """`fcntl` as `scene_store` uses it, telling the order of what happens into `order`."""

    LOCK_EX = 2

    def __init__(self, order: list[str]) -> None:
        self.order = order

    def flock(self, descriptor: int, operation: int) -> None:
        del descriptor
        assert operation == self.LOCK_EX
        self.order.append("lock")


class _HeldElsewhere:
    """`fcntl` while another process holds the lock file, until the test lets go of it."""

    LOCK_EX = 2

    def __init__(self) -> None:
        self.asked, self.free = threading.Event(), threading.Event()

    def flock(self, descriptor: int, operation: int) -> None:
        del descriptor, operation
        self.asked.set()
        assert self.free.wait(10.0)


async def test_a_save_nobody_waited_for_never_replaces_the_scene_that_was_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The disk stalled, the person was told that nothing was kept, and then the disk came back.
    path = tmp_path / SCENES_FILE
    store = JsonSceneStore(path)
    await store.save(scene(), most=3)
    dark = replace(scene("date night", "sc-9"), lights=(SceneLight(LAMP, False),))
    lock = _HeldElsewhere()
    monkeypatch.setattr(scene_store, "fcntl", lock)

    saving = asyncio.ensure_future(store.save(dark, most=3))
    assert await asyncio.to_thread(lock.asked.wait, 10.0)
    saving.cancel()  # what `wait_at_most` does after five seconds
    await asyncio.gather(saving, return_exceptions=True)
    lock.free.set()

    assert await store.load() == (scene(),), "read by the same thread, so after the late write"
    assert not (tmp_path / f".{SCENES_FILE}.tmp").exists()
    kept, _ = await store.save(dark, most=3)
    assert kept[0].lights == dark.lights, "the next save is a save"


async def test_a_write_takes_the_lock_before_it_reads_the_file_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read first and lock after, and a deletion that lands in between is written back over.
    order: list[str] = []
    real_read = scene_store.scenes_from_wire

    def reading(wire: object) -> tuple[AgentScene, ...]:
        order.append("read")
        return real_read(wire)  # type: ignore[arg-type]  # what json.loads made of the file

    path = tmp_path / SCENES_FILE
    await JsonSceneStore(path).save(scene("reading", "sc-2"), most=3)
    monkeypatch.setattr(scene_store, "fcntl", _Flock(order))
    monkeypatch.setattr(scene_store, "scenes_from_wire", reading)

    await JsonSceneStore(path).save(scene(), most=3)
    delete_scene(path, SceneId("sc-1"))

    assert order == ["lock", "read", "lock", "read"]


def test_the_commands_read_and_delete_the_file_directly(tmp_path: Path) -> None:
    path = tmp_path / SCENES_FILE

    assert read_scenes(path) == ()
    assert delete_scene(path, SceneId("sc-1")) is None
    assert not path.exists(), "deleting nothing writes nothing"


@pytest.mark.parametrize("failing", ["fingerprint", "load", "save", "delete"])
async def test_the_double_fails_every_method_on_demand(failing: str) -> None:
    store = InMemorySceneStore([scene()])
    store.failing = True
    calls: dict[str, Callable[[], object]] = {
        "fingerprint": store.fingerprint,
        "load": store.load,
        "save": lambda: store.save(scene("reading", "sc-2"), 2),
        "delete": lambda: store.delete(SceneId("sc-1")),
    }

    with pytest.raises(SceneStoreError):
        await calls[failing]()  # type: ignore[misc]  # each is a coroutine
    assert store.scenes == (scene(),)

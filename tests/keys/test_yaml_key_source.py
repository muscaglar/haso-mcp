"""The clients.yaml file source: what it reads, what it refuses, and what its errors may say."""

from __future__ import annotations

import asyncio
import gc
import os
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from haso_house.keys import YamlKeySource
from haso_house.ports import KeySourceError
from haso_house.testing import elm_clients
from tests.keys.rig import FIRST_HASH, FIXTURE, SECOND_HASH, clients, stuck_path, voice, write


async def refusal_of(source: YamlKeySource) -> str:
    """Load a file that must be refused and return what the refusal says, in both forms."""
    with pytest.raises(KeySourceError) as refusal:
        await source.load()
    assert refusal.value.__cause__ is None
    assert isinstance(refusal.value.__context__, KeySourceError | None)  # nothing of PyYAML's
    return f"{refusal.value} {refusal.value!r}"


async def test_the_documented_example_file_loads_into_the_elm_cottage_double(
    tmp_path: Path,
) -> None:
    path = Path(shutil.copy(FIXTURE, tmp_path / "clients.yaml"))

    assert await YamlKeySource(path).load() == elm_clients()


async def test_every_load_reads_the_file_again(tmp_path: Path) -> None:
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH), serial=1))
    source = YamlKeySource(path)
    assert (await source.load()).serial == 1

    write(path, clients(voice("kitchen-node", FIRST_HASH), serial=2))

    assert (await source.load()).serial == 2


# ------------------------------------------------------------------------------ fingerprint


async def test_the_fingerprint_holds_still_while_nobody_touches_the_file(tmp_path: Path) -> None:
    source = YamlKeySource(write(tmp_path / "clients.yaml", clients(serial=1)))

    assert await source.fingerprint() == await source.fingerprint()


async def test_an_edit_that_changes_the_size_changes_the_fingerprint(tmp_path: Path) -> None:
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH)))
    source = YamlKeySource(path)
    before = await source.fingerprint()
    times = path.stat()

    write(path, clients(voice("kitchen-node", FIRST_HASH, suspended=True)))
    os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))  # even with the old time stamp

    assert await source.fingerprint() != before


async def test_an_edit_of_the_same_size_changes_the_fingerprint_through_its_time(
    tmp_path: Path,
) -> None:
    # Swapping one hash for another, which is what a rotation does, keeps the size.
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH)))
    source = YamlKeySource(path)
    before = await source.fingerprint()
    times = path.stat()

    write(path, clients(voice("kitchen-node", SECOND_HASH)))
    os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns + 1_000_000_000))

    assert path.stat().st_size == times.st_size
    assert await source.fingerprint() != before


async def test_a_file_moved_into_place_changes_the_fingerprint_even_with_equal_size_and_time(
    tmp_path: Path,
) -> None:
    # Editors and configuration tools replace a file by renaming a new one over it.
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH)))
    source = YamlKeySource(path)
    before = await source.fingerprint()
    times = path.stat()

    fresh = write(tmp_path / "clients.yaml.new", clients(voice("kitchen-node", SECOND_HASH)))
    os.utime(fresh, ns=(times.st_atime_ns, times.st_mtime_ns))
    fresh.replace(path)

    assert await source.fingerprint() != before


# ------------------------------------------------------------------------------ failures


async def test_a_missing_file_is_a_key_source_error_that_names_the_file(tmp_path: Path) -> None:
    source = YamlKeySource(tmp_path / "nowhere" / "clients.yaml")

    said = await refusal_of(source)
    with pytest.raises(KeySourceError) as unseen:
        await source.fingerprint()

    assert "clients.yaml: does not exist" in said
    assert "clients.yaml: does not exist" in str(unseen.value)


async def test_something_that_is_not_a_file_is_a_key_source_error(tmp_path: Path) -> None:
    said = await refusal_of(YamlKeySource(tmp_path))

    assert "cannot be read (IsADirectoryError)" in said


async def test_broken_yaml_is_refused_without_quoting_the_broken_line(tmp_path: Path) -> None:
    # The slip an owner is most likely to make by hand: a quote that is never closed, and on a line
    # that holds a hash.
    path = tmp_path / "clients.yaml"
    path.write_text(f'serial: 1\nclients:\n  - id: kitchen-node\n    keys: ["{FIRST_HASH}\n')

    said = await refusal_of(YamlKeySource(path))

    assert "clients.yaml: not valid YAML, or a key written twice (near line" in said
    assert FIRST_HASH not in said


async def test_what_the_yaml_parser_says_is_never_passed_on(tmp_path: Path) -> None:
    # PyYAML's own message quotes what it could not read, and that may well be a hash. For an
    # alias nobody defined it spells the alias out, and here that is one.
    path = tmp_path / "clients.yaml"
    path.write_text(
        f"serial: 1\nclients:\n  - id: kitchen-node\n    kind: voice\n"
        f"    keys:\n      - sha256: *{FIRST_HASH}\n"
    )
    with pytest.raises(yaml.YAMLError, match=FIRST_HASH):
        yaml.safe_load(path.read_text())

    said = await refusal_of(YamlKeySource(path))

    assert "clients.yaml: not valid YAML, or a key written twice (near line 6)" in said
    assert FIRST_HASH not in said


TOO_DEEP = sys.getrecursionlimit()  # every level of nesting costs the YAML library a frame or more

UNBUILDABLE = {
    "a day that does not exist": "not_after: 2027-02-30T00:00:00Z",
    "a number without digits": "note: 0b_",
    "a number without end": "note: " + "7" * 5000,
    "nesting without end": "note: " + "[" * TOO_DEEP + "]" * TOO_DEEP,
}


@pytest.mark.parametrize("case", UNBUILDABLE)
async def test_a_value_yaml_cannot_build_is_the_ports_error_and_is_not_quoted(
    case: str, tmp_path: Path
) -> None:
    # The YAML library lets these out as a bare ValueError or RecursionError, whose text may
    # repeat what the file holds. A source that let them through would break its port.
    gc.collect()  # what an earlier test left behind is cleared HERE, not at the recursion limit
    written = UNBUILDABLE[case]
    path = tmp_path / "clients.yaml"
    path.write_text(
        f"serial: 1\nclients:\n  - id: kitchen-node\n    kind: voice\n    keys:\n"
        f"      - sha256: {FIRST_HASH}\n        {written}\n"
    )

    said = await refusal_of(YamlKeySource(path))

    assert "clients.yaml: holds a value YAML cannot build" in said
    assert written.split(": ")[1][:10] not in said
    assert FIRST_HASH not in said


async def test_a_not_after_left_blank_is_refused_and_does_not_mean_never(tmp_path: Path) -> None:
    # Half-way through a rotation: the line is there, the date is still to be filled in.
    path = tmp_path / "clients.yaml"
    path.write_text(
        f"serial: 1\nclients:\n  - id: kitchen-node\n    kind: voice\n    keys:\n"
        f"      - sha256: {FIRST_HASH}\n        not_after:\n"
    )

    said = await refusal_of(YamlKeySource(path))

    assert "clients[0].keys[0].not_after (client 'kitchen-node')" in said


async def test_bytes_that_are_not_text_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "clients.yaml"
    path.write_bytes(b"serial: 1\nclients: \xff\xfe\x00\n")

    assert "not valid YAML" in await refusal_of(YamlKeySource(path))


async def test_an_empty_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "clients.yaml"
    path.write_text("")

    assert "clients.yaml: the document: must be a mapping" in await refusal_of(YamlKeySource(path))


async def test_an_invalid_document_names_the_file_the_path_and_the_client_never_a_hash(
    tmp_path: Path,
) -> None:
    raw = clients(voice("kitchen-node", FIRST_HASH), voice("lounge-node", FIRST_HASH))
    path = write(tmp_path / "clients.yaml", raw)

    said = await refusal_of(YamlKeySource(path))

    assert str(path) in said
    assert "clients[1].keys[0].sha256 (client 'lounge-node')" in said
    assert FIRST_HASH not in said


async def test_a_key_written_twice_is_refused_instead_of_the_last_one_winning(
    tmp_path: Path,
) -> None:
    # PyYAML alone would read this client as NOT suspended, without a word.
    path = tmp_path / "clients.yaml"
    path.write_text(
        "serial: 1\nclients:\n  - id: retired-node\n    kind: voice\n"
        "    suspended: true\n    area: study\n    suspended: false\n"
    )
    assert yaml.safe_load(path.read_text())["clients"][0]["suspended"] is False

    said = await refusal_of(YamlKeySource(path))

    assert "a key written twice (near line 3)" in said


async def test_an_anchor_may_be_reused_but_a_merge_that_is_then_overridden_is_refused(
    tmp_path: Path,
) -> None:
    # Home Assistant owners write anchors and merge keys by habit. Reuse is harmless. A merge that
    # is overridden is how `suspended: true` turns into `false` three lines further down.
    path = tmp_path / "clients.yaml"
    path.write_text(
        "serial: 1\nclients:\n  - id: kitchen-node\n    kind: voice\n"
        "    scopes: &node [house:act, house:read, node:self]\n    limits: &slow\n"
        "      act_per_minute: 5\n  - id: lounge-node\n    kind: voice\n    scopes: *node\n"
        "    limits:\n      <<: *slow\n"
    )
    kitchen, lounge = (entry.client for entry in (await YamlKeySource(path).load()).entries)
    assert (lounge.scopes, lounge.limits) == (kitchen.scopes, kitchen.limits)
    assert lounge.limits.act_per_minute == 5

    path.write_text(
        "serial: 2\nclients:\n  - &retired\n    id: retired-node\n    kind: voice\n"
        "    suspended: true\n  - <<: *retired\n    id: study-node\n    suspended: false\n"
    )
    merged = yaml.safe_load(path.read_text())["clients"][1]
    assert merged["suspended"] is False, "PyYAML alone lets the override win, without a word"

    said = await refusal_of(YamlKeySource(path))

    assert "a key written twice (near line 7)" in said


async def test_a_tag_that_would_build_a_python_object_is_refused(tmp_path: Path) -> None:
    # The loader must stay a SAFE one: with an unsafe loader this file would be read as a plain
    # mapping (and a nastier tag would run code); a safe loader refuses the tag itself.
    path = tmp_path / "clients.yaml"
    path.write_text("!!python/object/apply:builtins.dict\n- [[serial, 1]]\n")

    said = await refusal_of(YamlKeySource(path))

    assert "not valid YAML" in said


# ------------------------------------------------------------------------------ off the event loop


class _WatchedPath(Path):
    """A path that remembers which threads opened or examined it."""

    threads: list[int]

    def open(self, *args: Any, **kwargs: Any) -> Any:
        self.threads.append(threading.get_ident())
        return cast("Any", super().open(*args, **kwargs))

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        self.threads.append(threading.get_ident())
        return super().stat(follow_symlinks=follow_symlinks)


async def test_the_blocking_file_work_happens_off_the_event_loop(tmp_path: Path) -> None:
    path = _WatchedPath(write(tmp_path / "clients.yaml", clients(serial=1)))
    path.threads = []
    source = YamlKeySource(path)

    await source.fingerprint()
    await source.load()

    assert len(path.threads) >= 2
    assert threading.get_ident() not in path.threads


@pytest.mark.parametrize("asked", ["fingerprint", "load"])
async def test_a_file_system_that_stopped_answering_strands_one_thread_of_the_sources_own(
    asked: str, tmp_path: Path
) -> None:
    # A blocked stat() or open() cannot be interrupted. Were every poll to park another thread of
    # the event loop's shared pool, that pool would run dry, and with it whatever else uses it.
    shared = ThreadPoolExecutor(max_workers=2)
    asyncio.get_running_loop().set_default_executor(shared)
    path = stuck_path(write(tmp_path / "clients.yaml", clients(serial=1)))
    path.answering.clear()
    source = YamlKeySource(path)
    work = source.fingerprint if asked == "fingerprint" else source.load
    try:
        polls = [asyncio.ensure_future(work()) for _ in range(6)]
        assert await asyncio.to_thread(path.entered.wait, 10)
        for poll in polls:  # what the registry does when its wait runs out
            poll.cancel()
        await asyncio.gather(*polls, return_exceptions=True)

        assert path.asked == 1
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "ran"), timeout=10) == "ran"
    finally:
        path.answering.set()

    await work()
    await work()
    assert path.asked == 3  # the polls given up on never ran, not even afterwards

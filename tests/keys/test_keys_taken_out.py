"""A key that was taken out stays out, whatever clients file comes after it.

A file put back from a backup, or pushed from the machine with the older copy, gave a lost phone
its key again. Its serial tells nothing: the RUNBOOK has everybody raise it. So the server
remembers what was taken away, over restarts too, and never refuses the file for it.
"""

from __future__ import annotations

import asyncio
import json
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house.domain import Client, ClientEntry, ClientId, ClientsDocument, KeyStatus
from haso_house.keys import (
    KEY_MEMORY_FILE,
    KeyMemory,
    KeyMemoryError,
    KeyRegistry,
    give_back,
    read_known_keys,
)
from haso_house.ports import LogEvent
from haso_house.testing import (
    FakeClock,
    RecordingTelemetry,
    client_entry,
    clients_document,
    kitchen_node,
    voice_client,
)
from tests.keys.rig import ScriptedSource, outcome_of, stuck_path

MAC, PHONE = voice_client("mac", area="study"), voice_client("phone", area="study")
MAC_KEY, PHONE_KEY, NEW_KEY = "mac-key", "phone-key", "a-new-phone-key"
BOTH = (client_entry(MAC, MAC_KEY), client_entry(PHONE, PHONE_KEY))
WITHOUT = (client_entry(MAC, MAC_KEY),)


class Server:
    """A registry over one `data_dir`, which a restart leaves as it is."""

    def __init__(self, data_dir: Path | None, clock: FakeClock) -> None:
        self.path = None if data_dir is None else data_dir / KEY_MEMORY_FILE
        self.clock = clock
        self.source = ScriptedSource(ClientsDocument(0, ()))
        self.restart()

    def restart(self) -> None:
        self.telemetry = RecordingTelemetry()
        self.registry = KeyRegistry(
            self.source, self.clock, self.telemetry, memory=KeyMemory(self.clock, self.path)
        )

    async def load(self, serial: int, *entries: ClientEntry) -> None:
        self.source.edit(clients_document(*entries, serial=serial))
        await self.registry.reload()

    def opens(self, key: str) -> bool:
        """What the gate asks: a key of a client that is there and is not suspended."""
        check = self.registry.authenticate(key)
        client = check.client
        return check.status is KeyStatus.VALID and client is not None and not client.suspended

    def said(self, event: LogEvent) -> list[tuple[object, object]]:
        fields = [recorded.fields for recorded in self.telemetry.events_named(event)]
        return [(each["key_owner"], each["serial"]) for each in fields]


@pytest.fixture
def server(tmp_path: Path, clock: FakeClock) -> Server:
    return Server(tmp_path, clock)


# ------------------------------------------------------------------------------ what stays out


@pytest.mark.parametrize("serial", [9, 12, 13, 99], ids=["older", "same", "raised", "far ahead"])
@pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
async def test_an_older_file_does_not_give_a_key_back_that_was_taken_out(
    server: Server, serial: int, restarted: bool
) -> None:
    await server.load(8, *BOTH)
    await server.load(12, *WITHOUT)
    assert server.said(LogEvent.KEYS_TAKEN_OUT) == [("phone", 12)]
    if restarted:
        server.restart()

    await server.load(serial, *BOTH)

    assert (server.opens(MAC_KEY), server.opens(PHONE_KEY)) == (True, False)
    assert server.registry.serial == serial, "the file is taken, without what it would revive"
    assert server.said(LogEvent.KEYS_KEPT_OUT) == [("phone", serial)]


async def test_an_older_file_put_back_is_told_of_when_it_comes_to_what_is_in_force(
    server: Server,
) -> None:
    """Without the key it would revive it IS the file in force: the poll must not pass over it."""
    await server.load(8, *WITHOUT, client_entry(PHONE, PHONE_KEY, NEW_KEY))
    await server.load(8, *WITHOUT, client_entry(PHONE, NEW_KEY))

    server.source.edit(
        clients_document(*WITHOUT, client_entry(PHONE, PHONE_KEY, NEW_KEY), serial=8)
    )
    loaded = await server.registry.reload_if_changed()

    assert server.said(LogEvent.KEYS_KEPT_OUT) == [("phone", 8)]
    assert loaded is True, "so that it is put on record"
    assert server.registry.changed == frozenset(), "and nobody's stream is ended for it"
    assert (server.opens(NEW_KEY), server.opens(PHONE_KEY)) == (True, False)
    assert await server.registry.reload_if_changed() is False, "once, not at every poll"


async def test_a_key_taken_out_while_the_server_was_off_is_noticed_and_stays_out(
    server: Server,
) -> None:
    await server.load(8, *BOTH)
    server.restart()
    await server.load(9, *WITHOUT)
    assert server.said(LogEvent.KEYS_TAKEN_OUT) == [("phone", 9)]

    await server.load(10, *BOTH)

    assert not server.opens(PHONE_KEY)


async def test_a_phone_that_is_found_again_is_let_in_by_a_new_key_beside_the_old_line(
    server: Server,
) -> None:
    await server.load(1, *BOTH)
    await server.load(2, *WITHOUT)

    await server.load(3, *WITHOUT, client_entry(PHONE, PHONE_KEY, NEW_KEY))

    assert (server.opens(NEW_KEY), server.opens(PHONE_KEY)) == (True, False)


async def test_a_key_that_moves_to_another_entry_was_not_taken_out(server: Server) -> None:
    await server.load(1, *BOTH)
    renamed = voice_client("hall-phone", area="study")

    await server.load(2, *WITHOUT, client_entry(renamed, PHONE_KEY))

    assert server.opens(PHONE_KEY)
    assert server.said(LogEvent.KEYS_TAKEN_OUT) == []


@pytest.mark.parametrize("serial", [1, 0], ids=["the same serial", "a lower one"])
async def test_a_file_that_only_takes_away_is_taken_whatever_its_serial(
    server: Server, serial: int
) -> None:
    await server.load(1, *BOTH)

    await server.load(serial, *WITHOUT)

    assert (server.opens(MAC_KEY), server.opens(PHONE_KEY)) == (True, False)


def _suspended(client: Client) -> Client:
    return replace(client, suspended=True)


async def test_a_suspended_client_stays_so_until_a_file_with_a_higher_serial_lets_it_in(
    server: Server,
) -> None:
    await server.load(7, *WITHOUT, client_entry(_suspended(PHONE), PHONE_KEY))
    await server.load(5, *WITHOUT, client_entry(_suspended(PHONE), PHONE_KEY))
    server.restart()

    await server.load(7, *BOTH)
    assert not server.opens(PHONE_KEY)
    assert server.said(LogEvent.KEYS_KEPT_SUSPENDED) == [("phone", 7)]

    await server.load(8, *BOTH)
    assert server.opens(PHONE_KEY)
    assert server.said(LogEvent.KEYS_KEPT_SUSPENDED) == [("phone", 7)], "said once, of that file"


def _named(name: str, *, suspended: bool = False) -> ClientEntry:
    """The one phone, with its one key, under the name that some file gave it."""
    return client_entry(replace(PHONE, client_id=ClientId(name), suspended=suspended), PHONE_KEY)


@pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
@pytest.mark.parametrize(
    "files",
    [
        [_named("phone"), _named("ben-phone"), _named("ben-phone", suspended=True)],
        [_named("phone"), _named("ben-phone", suspended=True)],
        [_named("phone"), _named("hall-phone"), _named("ben-phone", suspended=True)],
    ],
    ids=["renamed before", "renamed in the same edit", "renamed twice"],
)
async def test_a_file_from_before_a_rename_does_not_let_a_suspended_phone_in(
    server: Server, files: list[ClientEntry], restarted: bool
) -> None:
    for serial, entry in enumerate(files, start=1):
        await server.load(serial, *WITHOUT, entry)
    last = len(files)
    assert not server.opens(PHONE_KEY)
    if restarted:
        server.restart()

    # Every older file in turn, the oldest first: each one names the phone in another way.
    for serial, entry in enumerate(files[:-1], start=1):
        await server.load(serial, *WITHOUT, entry)
        assert not server.opens(PHONE_KEY)
        assert server.said(LogEvent.KEYS_KEPT_SUSPENDED)[-1] == (entry.client.client_id, serial)

    await server.load(last + 1, *WITHOUT, files[0])
    assert server.opens(PHONE_KEY), "a higher serial lets it in, whatever it calls the phone"


@pytest.mark.parametrize("order", [1, -1], ids=["the lost one first", "the lost one last"])
async def test_a_key_that_leaves_a_suspended_client_works_and_the_client_stays_suspended(
    server: Server, order: int
) -> None:
    """Two keys in one entry, of which one was lost: the other goes to an entry of its own."""
    await server.load(1, client_entry(_suspended(PHONE), PHONE_KEY, NEW_KEY))
    lost, kept = client_entry(_suspended(PHONE), PHONE_KEY), client_entry(MAC, NEW_KEY)

    await server.load(2, *(lost, kept)[::order])
    assert (server.opens(NEW_KEY), server.opens(PHONE_KEY)) == (True, False)

    await server.load(2, *(client_entry(PHONE, PHONE_KEY), kept)[::order])
    assert (server.opens(NEW_KEY), server.opens(PHONE_KEY)) == (True, False)
    assert server.said(LogEvent.KEYS_KEPT_SUSPENDED) == [("phone", 2)]


async def test_a_copy_that_changes_nothing_still_says_who_stays_suspended_and_a_lost_memory(
    server: Server,
) -> None:
    held = client_entry(replace(PHONE, suspended=True), PHONE_KEY)
    await server.load(7, *WITHOUT, held)
    server.source.edit(clients_document(*BOTH, serial=7))

    assert await server.registry.reload_if_changed() is True

    assert server.said(LogEvent.KEYS_KEPT_SUSPENDED) == [("phone", 7)]
    assert not server.opens(PHONE_KEY)
    assert server.path is not None
    server.path.write_text("{")
    server.source.edit(clients_document(*WITHOUT, held, serial=7))
    assert await server.registry.reload_if_changed() is True
    assert len(server.telemetry.events_named(LogEvent.KEYS_MEMORY_FAILED)) == 1


async def test_a_server_given_no_directory_remembers_for_as_long_as_it_runs(
    clock: FakeClock,
) -> None:
    server = Server(None, clock)
    await server.load(8, *BOTH)
    await server.load(12, *WITHOUT)
    await server.load(13, *BOTH)

    assert not server.opens(PHONE_KEY)


# ------------------------------------------------------------------------------ the way back


async def test_a_key_taken_out_by_mistake_is_given_back_on_the_machine(server: Server) -> None:
    assert server.path is not None
    await server.load(1, *BOTH)
    await server.load(2, client_entry(kitchen_node(), "kitchen-key"))  # another house's file

    assert give_back(server.path, frozenset({ClientId("phone")})) == 1
    await server.load(3, *BOTH)

    assert (server.opens(PHONE_KEY), server.opens(MAC_KEY)) == (True, False)
    assert give_back(server.path, frozenset({ClientId("nobody")})) == 0


# ------------------------------------------------------------------------------ the file itself


async def test_the_memory_holds_hashes_ids_and_dates_for_its_owner_alone(server: Server) -> None:
    assert server.path is not None
    await server.load(1, *BOTH)
    await server.load(2, *WITHOUT)

    written = server.path.read_text()
    assert stat.S_IMODE(server.path.stat().st_mode) == 0o600
    assert MAC_KEY not in written and PHONE_KEY not in written
    known = read_known_keys(server.path)
    assert known is not None
    ((gone,),) = [tuple(known.taken_out.values())]
    assert (gone.client_id, gone.serial, gone.at) == ("phone", 2, server.clock.now())


async def test_a_load_that_changes_nothing_does_not_write(server: Server) -> None:
    assert server.path is not None
    await server.load(1, *BOTH)
    before = server.path.stat().st_ino
    server.restart()

    await server.registry.reload()

    assert server.path.stat().st_ino == before


@pytest.mark.parametrize(
    "damage",
    [
        "{",
        "[]",
        "null",
        json.dumps({"format": 2, "in_force": {}, "taken_out": {}, "suspended": {}}),
        json.dumps({"format": 1, "in_force": {"a": 7}, "taken_out": {}, "suspended": {}}),
        json.dumps({"format": 1, "in_force": {}, "taken_out": {}, "suspended": {"a": "x"}}),
        json.dumps({"format": 1, "in_force": {}, "taken_out": {"a": {}}, "suspended": {}}),
    ],
)
async def test_a_damaged_memory_is_said_and_left_as_it_is_and_the_file_is_taken(
    server: Server, damage: str
) -> None:
    assert server.path is not None
    server.path.write_text(damage)

    await server.load(1, *BOTH)
    await server.load(2, *WITHOUT)
    await server.load(3, *BOTH)

    assert (server.opens(MAC_KEY), server.opens(PHONE_KEY)) == (True, False), "it saw it itself"
    failed = [each.fields for each in server.telemetry.events_named(LogEvent.KEYS_MEMORY_FAILED)]
    assert [each["operation"] for each in failed] == ["load"] * 3
    assert server.path.read_text() == damage
    with pytest.raises(KeyMemoryError, match=r"^client_keys\.json could not be read or written"):
        give_back(server.path, frozenset({ClientId("phone")}))


async def test_what_could_not_be_written_is_written_beside_what_is_there_at_the_next_load(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    spare = client_entry(voice_client("spare", area="study"), "spare-key")
    await server.load(1, *BOTH, spare)
    with monkeypatch.context() as full:

        def no_space(_: Path, target: Path) -> Path:
            raise OSError(28, "No space left on device", str(target))

        full.setattr(Path, "replace", no_space)
        await server.load(2, *WITHOUT, spare)  # a full disk keeps no lost phone's key alive
        assert not server.opens(PHONE_KEY)
    (failed,) = server.telemetry.events_named(LogEvent.KEYS_MEMORY_FAILED)
    assert failed.fields == {"operation": "put", "error_type": "OSError"}

    for serial in (3, 4):  # the file still holds the key: there is room again, and an older copy
        await server.load(serial, *BOTH, spare)
        assert (server.opens(PHONE_KEY), server.opens("spare-key")) == (False, True)
        server.restart()


async def test_a_memory_that_can_be_read_again_counts_beside_what_was_seen_meanwhile(
    server: Server,
) -> None:
    assert server.path is not None
    stolen = client_entry(_suspended(PHONE), PHONE_KEY)
    await server.load(12, *WITHOUT, stolen)
    kept = server.path.read_text()
    server.path.write_text("{")
    server.restart()
    await server.load(9, *WITHOUT, stolen)
    server.path.write_text(kept)  # the owner repaired it

    await server.load(10, *BOTH)

    assert not server.opens(PHONE_KEY), "10 is above 9, which this process saw, and not above 12"


async def test_a_disk_that_does_not_answer_holds_no_lost_key_alive_for_more_than_five_seconds(
    server: Server, clock: FakeClock
) -> None:
    assert server.path is not None
    server.path = disk = stuck_path(server.path)
    server.restart()
    await server.load(1, *BOTH)
    disk.answering.clear()
    disk.entered.clear()

    revoking = asyncio.create_task(server.load(2, *WITHOUT))
    assert await asyncio.to_thread(disk.entered.wait, 30)
    await clock.advance(5.0)
    await outcome_of(revoking)

    assert (server.opens(MAC_KEY), server.opens(PHONE_KEY)) == (True, False)
    (failed,) = server.telemetry.events_named(LogEvent.KEYS_MEMORY_FAILED)
    assert failed.fields == {"operation": "load", "error_type": "TimeoutError"}

    disk.answering.set()
    await server.load(3, *BOTH)
    assert not server.opens(PHONE_KEY)

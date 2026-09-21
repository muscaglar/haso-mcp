"""Reloading the clients document: revocation within seconds, by reload and by the poll."""

from __future__ import annotations

from pathlib import Path

from haso_house.domain.client_keys import KeyStatus
from haso_house.keys import KeyRegistry, YamlKeySource
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.testing.builders import client_entry, clients_document
from haso_house.testing.elm_cottage import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    elm_clients,
    kitchen_node,
    lounge_node,
)
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryKeySource
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.keys.clients_file import (
    FIRST_HASH,
    FIRST_KEY,
    SECOND_HASH,
    SECOND_KEY,
    clients,
    voice,
    write,
)
from tests.keys.scripted_source import KITCHEN, without_the_kitchen


async def test_a_reload_puts_the_new_document_in_force_and_says_so(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()

    source.replace(without_the_kitchen(serial=4))
    await registry.reload()

    assert registry.serial == 4
    loaded = telemetry.events_named(LogEvent.KEYS_LOADED)
    assert [event.fields for event in loaded] == [
        {"serial": 3, "clients": 5},
        {"serial": 4, "clients": 4},
    ]
    assert {event.level for event in loaded} == {LogLevel.INFO}


async def test_after_a_reload_that_removed_a_client_its_key_is_unknown_and_it_is_gone(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.VALID

    source.replace(without_the_kitchen())
    await registry.reload()

    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN
    assert registry.get(KITCHEN) is None
    assert KITCHEN not in [client.client_id for client in registry.everyone()]
    assert registry.authenticate(LOUNGE_NODE_KEY).principal == lounge_node()


async def test_the_poll_reloads_only_when_the_fingerprint_changed_and_says_whether_it_did(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)

    assert await registry.reload_if_changed() is True  # nothing was loaded yet
    assert await registry.reload_if_changed() is False
    assert await registry.reload_if_changed() is False
    assert source.loads == 1

    source.replace(without_the_kitchen())

    assert await registry.reload_if_changed() is True
    assert source.loads == 2
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN
    assert await registry.reload_if_changed() is False
    assert len(telemetry.events_named(LogEvent.KEYS_LOADED)) == 2


async def test_a_forced_reload_is_remembered_so_the_next_poll_does_not_load_again(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)

    await registry.reload()

    assert await registry.reload_if_changed() is False
    assert source.loads == 1


async def test_a_forced_reload_loads_even_when_nothing_changed(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)

    await registry.reload()
    await registry.reload()

    assert source.loads == 2


async def test_deleting_a_clients_line_from_the_file_revokes_its_key_at_the_next_poll(
    tmp_path: Path, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    both = clients(voice("kitchen-node", FIRST_HASH), voice("lounge-node", SECOND_HASH), serial=1)
    path = write(tmp_path / "clients.yaml", both)
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry)
    await registry.reload()
    assert registry.authenticate(FIRST_KEY).status is KeyStatus.VALID

    write(path, clients(voice("lounge-node", SECOND_HASH), serial=2))

    assert await registry.reload_if_changed() is True
    assert registry.authenticate(FIRST_KEY).status is KeyStatus.UNKNOWN
    assert registry.authenticate(SECOND_KEY).status is KeyStatus.VALID
    assert registry.get(KITCHEN) is None
    assert await registry.reload_if_changed() is False


async def test_suspending_a_client_in_the_file_shows_at_the_next_poll(
    tmp_path: Path, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH)))
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry)
    await registry.reload()

    write(path, clients(voice("kitchen-node", FIRST_HASH, suspended=True), serial=2))
    await registry.reload_if_changed()

    check = registry.authenticate(FIRST_KEY)
    assert check.status is KeyStatus.VALID
    assert check.client is not None
    assert check.client.suspended
    assert not registry.everyone()[0].has_scope(next(iter(check.client.scopes)))


async def test_a_rotation_end_to_end_adds_the_next_key_then_retires_the_old_one(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(clients_document(client_entry(kitchen_node(), "old-key")))
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()

    source.replace(clients_document(client_entry(kitchen_node(), "old-key", "next-key"), serial=2))
    await registry.reload_if_changed()
    during = [registry.authenticate(key).status for key in ("old-key", "next-key")]

    source.replace(clients_document(client_entry(kitchen_node(), "next-key"), serial=3))
    await registry.reload_if_changed()
    after = [registry.authenticate(key).status for key in ("old-key", "next-key")]

    assert during == [KeyStatus.VALID, KeyStatus.VALID]
    assert after == [KeyStatus.UNKNOWN, KeyStatus.VALID]

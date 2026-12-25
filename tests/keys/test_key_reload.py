"""Reloading the clients document (revocation within seconds) and reporting when keys expire."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from haso_house.domain import (
    ClientEntry,
    ClientId,
    ClientsDocument,
    KeyAloneScope,
    KeyCheck,
    KeyStatus,
    WitnessScope,
    key_hash,
)
from haso_house.keys import KeyRegistry, YamlKeySource, generate_key
from haso_house.ports import LogEvent, LogLevel, MetricName
from haso_house.testing import (
    ELM_EPOCH,
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    FakeClock,
    InMemoryKeySource,
    RecordingTelemetry,
    client_entry,
    clients_document,
    elm_clients,
    kitchen_node,
    lounge_node,
)
from tests.keys.rig import (
    FIRST_HASH,
    FIRST_KEY,
    KITCHEN,
    SECOND_HASH,
    SECOND_KEY,
    clients,
    voice,
    without_the_kitchen,
    write,
)

# ------------------------------------------------------------------------------------------------
# Reloading the clients document: revocation within seconds, by reload and by the poll.
# ------------------------------------------------------------------------------------------------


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
        {"serial": 3, "clients": 4, "all_area_clients": 0},
        {"serial": 4, "clients": 3, "all_area_clients": 0},
    ]
    assert {event.level for event in loaded} == {LogLevel.INFO}


async def test_a_load_counts_the_clients_that_reach_all_areas(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    by_key = replace(kitchen_node(), key_alone=KeyAloneScope(all_areas=True))
    by_witness = replace(lounge_node(), witness_scope=WitnessScope(all_areas=True))
    entries = (client_entry(by_key, FIRST_KEY), client_entry(by_witness, SECOND_KEY))
    registry = KeyRegistry(InMemoryKeySource(clients_document(*entries)), clock, telemetry)

    await registry.reload()

    (loaded,) = telemetry.events_named(LogEvent.KEYS_LOADED)
    assert loaded.fields == {"serial": 1, "clients": 2, "all_area_clients": 2}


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


async def test_a_load_tells_which_clients_it_changed_and_no_others(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    assert len(registry.changed) == 4, "at first, everybody"

    await registry.reload()
    assert registry.changed == frozenset(), "a SIGHUP with nothing new"

    kitchen, lounge, *others = elm_clients().entries
    one_key_less = replace(kitchen, keys=kitchen.keys[1:])
    source.replace(clients_document(one_key_less, lounge, *others[1:], serial=4))
    await registry.reload()
    assert registry.changed == {KITCHEN, others[0].client.client_id}, "a key less, an entry less"


async def test_a_file_written_again_as_it_was_is_no_new_document_to_a_poll(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()

    source.replace(elm_clients())
    assert await registry.reload_if_changed() is False
    assert source.loads == 2
    assert await registry.reload_if_changed() is False
    assert source.loads == 2, "its new fingerprint is known"
    assert len(telemetry.events_named(LogEvent.KEYS_LOADED)) == 1

    await registry.reload()  # a SIGHUP is always answered
    assert len(telemetry.events_named(LogEvent.KEYS_LOADED)) == 2

    source.failing = True
    assert await registry.reload_if_changed() is False
    source.failing = False
    source.replace(elm_clients())  # a bad edit, taken back: the log says that it loads again
    assert await registry.reload_if_changed() is True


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
    during = [registry.authenticate(key) for key in ("old-key", "next-key")]

    source.replace(clients_document(client_entry(kitchen_node(), "next-key"), serial=3))
    await registry.reload_if_changed()
    after = [registry.authenticate(key) for key in ("old-key", "next-key")]

    # Mid-rotation both keys are the kitchen node's; afterwards the old one is nobody's.
    assert during == [KeyCheck(KeyStatus.VALID, kitchen_node())] * 2
    assert after == [KeyCheck(KeyStatus.UNKNOWN), KeyCheck(KeyStatus.VALID, kitchen_node())]


async def test_a_call_that_waited_can_ask_whether_its_own_key_is_still_good(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ends = clock.now() + timedelta(days=1)
    old = client_entry(kitchen_node(), "old-key", not_after=ends).keys
    new = client_entry(kitchen_node(), "new-key").keys
    both = clients_document(ClientEntry(kitchen_node(), old + new))
    source = InMemoryKeySource(both)
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()

    def still(*keys: str, of: ClientId = KITCHEN) -> list[bool]:
        return [registry.still_opens(of, key_hash(key)) for key in keys]

    assert still("old-key", "new-key", "a-strangers-key") == [True, True, False]
    assert still("new-key", of=ClientId("lounge-node")) == [False], "nobody else's key counts"
    await clock.advance(86_400.0)
    assert still("old-key", "new-key") == [False, True], "expired, and still in the file"
    source.replace(clients_document(ClientEntry(kitchen_node(), old), serial=2))
    await registry.reload_if_changed()
    assert still("old-key", "new-key") == [False, False]


def as_an_owner_writes_it(*keys: tuple[str, str | None]) -> str:
    """clients.yaml as TEXT: each hash as keygen prints it, each expiry without quotes."""
    text = (
        "serial: 1\nclients:\n  - id: kitchen-node\n    kind: voice\n"
        "    scopes: [house:act, house:read, node:self]\n    area: kitchen\n    keys:\n"
    )
    for stored, not_after in keys:
        text += f"      - sha256: {stored}\n"
        text += "" if not_after is None else f"        not_after: {not_after}\n"
    return text


@pytest.mark.parametrize(
    "not_after", ["2026-06-01T12:00:00Z", "2026-06-01 13:00:00 +01:00"], ids=["zulu", "offset"]
)
async def test_a_file_written_by_hand_carries_a_key_from_keygen_to_its_expiry_and_its_rotation(
    not_after: str, tmp_path: Path, telemetry: RecordingTelemetry
) -> None:
    # An UNQUOTED timestamp is built by the YAML library, not by the parser. A file that stops
    # loading is silent: the old document stays in force, and with it every key it revoked.
    clock = FakeClock(datetime(2026, 6, 1, 11, 59, 50, tzinfo=UTC))
    (first, first_hash), (second, second_hash) = generate_key(), generate_key()
    path = tmp_path / "clients.yaml"
    path.write_text(as_an_owner_writes_it((first_hash, not_after)))
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry)
    await registry.reload()
    kitchen = registry.get(KITCHEN)
    assert kitchen is not None

    assert registry.authenticate(first) == KeyCheck(KeyStatus.VALID, kitchen)
    await clock.advance(10)  # noon passes; nobody reloads anything
    assert registry.authenticate(first) == KeyCheck(KeyStatus.EXPIRED, kitchen)

    path.write_text(as_an_owner_writes_it((first_hash, not_after), (second_hash, None)))
    assert await registry.reload_if_changed() is True
    assert registry.authenticate(second) == KeyCheck(KeyStatus.VALID, kitchen)
    assert registry.authenticate(first).status is KeyStatus.EXPIRED

    path.write_text(as_an_owner_writes_it((second_hash, None)))
    assert await registry.reload_if_changed() is True
    assert registry.authenticate(first) == KeyCheck(KeyStatus.UNKNOWN)
    assert registry.authenticate(second).status is KeyStatus.VALID


# ------------------------------------------------------------------------------------------------
# Expiry reporting: one gauge, the soonest client's, and a warning per client before its last
# key runs out. The gauge names no client: `/metrics` needs no key; the warning says which.
# ------------------------------------------------------------------------------------------------

DAYS_LEFT = MetricName.KEY_DAYS_UNTIL_EXPIRY


def in_days(days: float) -> timedelta:
    return timedelta(days=days)


def kitchen_expiring_in(*days: float | None) -> ClientEntry:
    """The kitchen node with one key per figure; None stands for a key that never expires."""
    keys = tuple(
        client_entry(
            kitchen_node(),
            f"key-{at}",
            not_after=None if left is None else ELM_EPOCH + in_days(left),
        ).keys[0]
        for at, left in enumerate(days)
    )
    return ClientEntry(kitchen_node(), keys)


async def loaded(
    document: ClientsDocument,
) -> tuple[KeyRegistry, InMemoryKeySource, FakeClock, RecordingTelemetry]:
    source, clock, telemetry = InMemoryKeySource(document), FakeClock(), RecordingTelemetry()
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    return registry, source, clock, telemetry


def warnings_of(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    events = telemetry.events_named(LogEvent.KEYS_EXPIRING)
    assert all(event.level is LogLevel.WARNING for event in events)
    return [(event.fields["key_owner"], event.fields["days_left"]) for event in events]


EXPIRY_AT_LOAD: dict[str, tuple[tuple[float | None, ...], float, list[float]]] = {
    # the days each key has left (None: it never expires) -> the gauge, and what is warned about
    "inside the fortnight": ((10,), 10.0, [10.0]),
    "exactly fourteen days": ((14,), 14.0, [14.0]),
    "just outside": ((14.01,), 14.01, []),
    "already expired": ((-2.5,), -2.5, [-2.5]),
    "a key that never expires": ((None,), math.inf, []),
    "a rotation whose next key never expires": ((3, None), math.inf, []),
    "a rotation whose next key lasts": ((3, 200), 200.0, []),
    "a rotation whose keys both end soon": ((9, 3), 9.0, [9.0]),
    "no key at all": ((), math.inf, []),
}


@pytest.mark.parametrize("case", EXPIRY_AT_LOAD)
async def test_a_load_reports_the_days_the_longest_lived_key_has_left_and_warns_in_the_fortnight(
    case: str,
) -> None:
    days, gauge, warned = EXPIRY_AT_LOAD[case]

    _, _, _, telemetry = await loaded(clients_document(kitchen_expiring_in(*days)))

    assert telemetry.last(DAYS_LEFT) == gauge
    assert warnings_of(telemetry) == [("kitchen-node", left) for left in warned]


async def test_the_poll_keeps_the_gauge_current_and_repeats_the_warning_once_a_day() -> None:
    registry, _, clock, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))

    for _ in range(3):  # three polls, five seconds apart
        await clock.advance(5)
        assert await registry.reload_if_changed() is False
    assert warnings_of(telemetry) == [("kitchen-node", 10.0)]

    await clock.advance(43_200 - 15)  # half a day after the load
    await registry.reload_if_changed()
    assert telemetry.last(DAYS_LEFT) == 9.5
    assert warnings_of(telemetry) == [("kitchen-node", 10.0)]

    await clock.advance(43_200)
    await registry.reload_if_changed()
    assert telemetry.last(DAYS_LEFT) == 9.0
    assert warnings_of(telemetry) == [("kitchen-node", 10.0), ("kitchen-node", 9.0)]


async def test_a_key_that_comes_into_the_fortnight_while_the_server_runs_is_warned_about() -> None:
    registry, _, clock, telemetry = await loaded(clients_document(kitchen_expiring_in(15.5)))
    assert warnings_of(telemetry) == []

    for _ in range(2):
        await clock.advance(86_400)
        await registry.reload_if_changed()

    assert warnings_of(telemetry) == [("kitchen-node", 13.5)]


async def test_a_reload_warns_again_at_once() -> None:
    registry, source, _, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))

    source.replace(clients_document(kitchen_expiring_in(10), serial=2))
    await registry.reload_if_changed()

    assert warnings_of(telemetry) == [("kitchen-node", 10.0), ("kitchen-node", 10.0)]


async def test_the_gauge_is_the_soonest_of_every_clients_longest_lived_key() -> None:
    lounge = client_entry(lounge_node(), "lounge-key", not_after=ELM_EPOCH + in_days(40))

    _, _, _, telemetry = await loaded(clients_document(kitchen_expiring_in(3, 200), lounge))

    assert telemetry.last(DAYS_LEFT) == 40.0, "the kitchen has 200 days, the lounge 40"
    assert warnings_of(telemetry) == []


async def test_a_suspended_clients_old_key_hides_no_other_and_is_not_warned_about() -> None:
    retired = client_entry(
        replace(lounge_node(), suspended=True), "lounge-key", not_after=ELM_EPOCH - in_days(100)
    )

    _, _, _, telemetry = await loaded(clients_document(kitchen_expiring_in(2), retired))

    assert telemetry.last(DAYS_LEFT) == 2.0
    assert warnings_of(telemetry) == [("kitchen-node", 2.0)]


async def test_with_no_client_at_all_nothing_can_expire() -> None:
    _, _, _, telemetry = await loaded(clients_document())

    assert telemetry.last(DAYS_LEFT) == math.inf


async def test_a_client_that_left_the_document_no_longer_holds_the_gauge_down() -> None:
    # Its figure would otherwise stand forever and keep an expiry alert firing.
    lounge = client_entry(lounge_node(), "lounge-key")
    registry, source, _, telemetry = await loaded(clients_document(kitchen_expiring_in(3), lounge))
    assert telemetry.last(DAYS_LEFT) == 3.0

    source.replace(clients_document(lounge, serial=2))
    await registry.reload()
    gauges_after_the_reload = len(telemetry.metrics)
    await registry.reload_if_changed()

    assert telemetry.last(DAYS_LEFT) == math.inf, "the lounge's key never expires"
    assert len(telemetry.metrics) == gauges_after_the_reload + 1  # one gauge, whatever the clients


async def test_a_failing_poll_still_keeps_the_gauge_current() -> None:
    registry, source, clock, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))
    source.failing = True

    await clock.advance(86_400)
    assert await registry.reload_if_changed() is False

    assert telemetry.last(DAYS_LEFT) == 9.0

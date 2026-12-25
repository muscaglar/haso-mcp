"""A load that fails, hangs or is cancelled: the document in force stays, and it is said once.

The ten seconds a source is given and the hour between two lines about one lasting failure are
written as literals, never taken from the module under test: a test that scales with a figure
cannot notice it change.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house.domain import ClientsDocument, KeyStatus
from haso_house.keys import KeyRegistry, YamlKeySource
from haso_house.ports import KeySourceError, LogEvent, LogLevel
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    FakeClock,
    InMemoryKeySource,
    RecordingTelemetry,
    client_entry,
    clients_document,
    elm_clients,
    kitchen_node,
)
from tests.keys.rig import (
    FIRST_HASH,
    FIRST_KEY,
    SECOND_HASH,
    SECOND_KEY,
    ScriptedSource,
    clients,
    outcome_of,
    stuck_path,
    voice,
    without_the_kitchen,
    write,
)


async def test_when_the_source_fails_the_previous_document_stays_in_force(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()

    source.replace(without_the_kitchen())
    source.failing = True
    with pytest.raises(KeySourceError):
        await registry.reload()

    assert registry.serial == 3
    assert registry.authenticate(KITCHEN_NODE_KEY).principal == kitchen_node()
    failed = telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert [event.fields for event in failed] == [{"error_type": "KeySourceError"}]
    assert failed[0].level is LogLevel.ERROR
    assert len(telemetry.events_named(LogEvent.KEYS_LOADED)) == 1


async def test_when_the_file_turns_invalid_the_previous_document_stays_in_force(
    tmp_path: Path, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH), serial=1))
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry)
    await registry.reload()

    write(path, clients(voice("kitchen-node", FIRST_HASH, SECOND_HASH, FIRST_HASH), serial=2))

    assert await registry.reload_if_changed() is False
    assert registry.serial == 1
    assert registry.authenticate(FIRST_KEY).status is KeyStatus.VALID
    assert registry.authenticate(SECOND_KEY).status is KeyStatus.UNKNOWN
    failed = telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert [event.fields for event in failed] == [{"error_type": "KeySourceError"}]
    assert failed[0].level is LogLevel.ERROR


def _capped(own: int, serial: int) -> dict[str, object]:
    kitchen = voice("kitchen-node", FIRST_HASH, key_alone={"areas": ["kitchen"], "max_entities": 4})
    lounge = voice("lounge-node", SECOND_HASH, key_alone={"areas": ["lounge"], "max_entities": own})
    return clients(kitchen, lounge, serial=serial)


async def test_a_client_cap_above_the_policys_is_refused_at_the_load_and_names_key_and_bound(
    tmp_path: Path, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    path = write(tmp_path / "clients.yaml", _capped(own=8, serial=1))
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry, key_alone_ceiling=8)
    await registry.reload()  # at the policy's cap: it lowers nothing, and raises nothing
    assert registry.serial == 1

    write(path, _capped(own=9, serial=2))
    with pytest.raises(KeySourceError) as refusal:
        await registry.reload()

    assert str(refusal.value) == (
        "the clients document was not loaded: clients[1].key_alone.max_entities: must not be "
        "above key_alone_max_entities of policy.yaml (8): a client can only lower it"
    )
    assert registry.serial == 1  # the file of before stays in force, as after any failed load
    assert registry.authenticate(SECOND_KEY).status is KeyStatus.VALID
    assert len(telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)) == 1


async def test_with_no_ceiling_given_a_client_cap_is_held_to_the_default_of_six(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    node = kitchen_node()
    raised = replace(node, key_alone=replace(node.key_alone, max_entities=7))
    source = InMemoryKeySource(clients_document(client_entry(raised, KITCHEN_NODE_KEY)))

    with pytest.raises(KeySourceError, match=r"clients\[0\]\.key_alone\.max_entities: .*\(6\)"):
        await KeyRegistry(source, clock, telemetry).reload()


async def test_a_date_that_cannot_exist_fails_the_load_and_the_poll_carries_on(
    tmp_path: Path, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # YAML needs no quotes around a timestamp, and its library answers an impossible one with a
    # bare ValueError. The poll runs in a task of the container's: an error that got out of it
    # would end either the server or, unnoticed, revocation itself.
    path = write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH), serial=1))
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry)
    await registry.reload()

    path.write_text(
        f"serial: 2\nclients:\n  - id: kitchen-node\n    kind: voice\n    keys:\n"
        f"      - sha256: {SECOND_HASH}\n        not_after: 2027-02-30T00:00:00Z\n"
    )

    assert await registry.reload_if_changed() is False
    assert registry.serial == 1
    assert registry.authenticate(FIRST_KEY).status is KeyStatus.VALID
    assert registry.authenticate(SECOND_KEY).status is KeyStatus.UNKNOWN
    failed = telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert [event.fields for event in failed] == [{"error_type": "KeySourceError"}]
    assert failed[0].level is LogLevel.ERROR
    with pytest.raises(KeySourceError, match="cannot build"):
        await registry.reload()


@pytest.mark.parametrize("raised", [ValueError, RecursionError])
@pytest.mark.parametrize("failing", ["fingerprint", "load"])
async def test_whatever_a_source_raises_is_a_failed_load_and_its_words_go_nowhere(
    failing: str, raised: type[Exception], clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # A source that breaks its port must not be able to end the revocation poll, and what it
    # put into its error (a parser quoting the file, say) must not travel on.
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    source.edit(without_the_kitchen())
    broken = source.fingerprint_failures if failing == "fingerprint" else source.load_failures
    broken += [raised(f"invalid literal: {FIRST_HASH}")] * 2

    assert await registry.reload_if_changed() is False
    with pytest.raises(KeySourceError) as refusal:
        await registry.reload()

    assert registry.serial == 3
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.VALID
    failed = telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert [event.fields for event in failed] == [{"error_type": raised.__name__}] * 2
    assert raised.__name__ in str(refusal.value)
    assert FIRST_HASH not in f"{refusal.value} {refusal.value!r}"
    assert refusal.value.__cause__ is None
    assert refusal.value.__context__ is None


async def test_a_failed_first_load_raises_and_leaves_nobody_known(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = InMemoryKeySource(elm_clients())
    source.failing = True
    registry = KeyRegistry(source, clock, telemetry)

    with pytest.raises(KeySourceError, match="was not loaded"):
        await registry.reload()

    assert registry.serial == 0
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN


async def test_a_load_that_failed_is_tried_again_so_a_revocation_is_never_lost(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # The fingerprint of the edit was seen, then the read failed. Were that fingerprint
    # remembered, the next poll would see "no change" and the deleted client would keep its key.
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()

    source.edit(without_the_kitchen())
    source.load_failures.append(KeySourceError("a passing read error"))

    assert await registry.reload_if_changed() is False
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.VALID
    assert await registry.reload_if_changed() is True
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN


async def test_the_poll_logs_one_failure_once_but_a_new_failure_and_a_forced_reload_again(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    failures = lambda: len(telemetry.events_named(LogEvent.KEYS_LOAD_FAILED))  # noqa: E731

    source.load_failures += [KeySourceError("broken")] * 3
    for _ in range(3):
        assert await registry.reload_if_changed() is False
    assert failures() == 1  # every poll tried; one line in the log

    source.edit(elm_clients())
    source.load_failures.append(KeySourceError("broken in another way"))
    await registry.reload_if_changed()
    assert failures() == 2  # another edit, another line

    source.load_failures.append(KeySourceError("still broken"))
    with pytest.raises(KeySourceError):
        await registry.reload()
    assert failures() == 3  # somebody asked: always answered


async def test_the_same_trouble_after_a_load_that_worked_is_a_new_incident_and_is_said_at_once(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # The mount goes away, the owner looks (the file loads again), and minutes later it goes away
    # once more. Nothing but the success in between tells the second failure from the first.
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    failures = lambda: len(telemetry.events_named(LogEvent.KEYS_LOAD_FAILED))  # noqa: E731

    source.fingerprint_failures += [KeySourceError("gone")] * 2
    for _ in range(2):
        await clock.advance(5)
        assert await registry.reload_if_changed() is False
    assert failures() == 1

    await registry.reload()
    await clock.advance(600)
    source.fingerprint_failures.append(KeySourceError("gone"))
    assert await registry.reload_if_changed() is False

    assert failures() == 2, "held back for up to an hour, as if it had never stopped failing"


async def test_a_failure_that_lasts_is_said_again_once_an_hour_and_not_never(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # One line that scrolled out of the journal would leave nothing to say that the file on disk
    # is being ignored, revocations included.
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    failures = lambda: len(telemetry.events_named(LogEvent.KEYS_LOAD_FAILED))  # noqa: E731
    source.load_failures += [KeySourceError("broken")] * 4

    await registry.reload_if_changed()
    await clock.advance(3595)
    await registry.reload_if_changed()
    assert failures() == 1

    await clock.advance(5)
    await registry.reload_if_changed()
    assert failures() == 2

    await clock.advance(5)
    await registry.reload_if_changed()
    assert failures() == 2


class EditedWhileRead(ScriptedSource):
    """The owner saves while the file is read, `edits_left` times: what was read is a half of it."""

    def __init__(self, half: ClientsDocument, whole: ClientsDocument, edits_left: int = 1) -> None:
        super().__init__(half)
        self.whole, self.edits_left = whole, edits_left

    async def load(self) -> ClientsDocument:
        seen = await super().load()
        if self.edits_left:
            self.edits_left -= 1
            self.edit(self.whole)
        return seen


async def test_a_file_that_changes_while_it_is_read_is_read_again_and_no_half_is_put_in_force(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # Cut off before `suspended: true`, the file is as valid as the whole one, and lets it in.
    entry = client_entry(kitchen_node(), KITCHEN_NODE_KEY)
    suspended = replace(entry, client=replace(entry.client, suspended=True))
    source = EditedWhileRead(clients_document(entry), clients_document(suspended))
    registry = KeyRegistry(source, clock, telemetry)

    assert await registry.reload_if_changed() is True

    principal = registry.authenticate(KITCHEN_NODE_KEY).principal
    assert principal is not None
    assert principal.suspended
    assert len(telemetry.events_named(LogEvent.KEYS_LOADED)) == 1
    assert await registry.reload_if_changed() is False, "and it is the last edit that is in force"


async def test_a_file_that_never_stops_changing_is_a_failed_load(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = EditedWhileRead(elm_clients(), elm_clients(), edits_left=99)

    with pytest.raises(KeySourceError, match="went on changing"):
        await KeyRegistry(source, clock, telemetry).reload()

    assert source.loads == 3


# ------------------------------------------------------------------------------ waits and ownership


async def test_a_source_that_does_not_answer_is_given_up_on_and_counts_as_a_failure(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    source.edit(without_the_kitchen())
    source.hang = True

    poll = asyncio.create_task(registry.reload_if_changed())
    await clock.advance(9.999)
    assert not poll.done()
    await clock.advance(0.001)

    assert await outcome_of(poll) is False
    assert source.cancelled == 1
    assert clock.sleepers == 0
    assert registry.serial == 3
    failed = telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert [event.fields for event in failed] == [{"error_type": "TimeoutError"}]


async def test_polls_of_a_file_system_that_stopped_answering_park_one_thread_between_them(
    tmp_path: Path, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    path = stuck_path(write(tmp_path / "clients.yaml", clients(voice("kitchen-node", FIRST_HASH))))
    registry = KeyRegistry(YamlKeySource(path), clock, telemetry)
    await registry.reload()
    asked_before = path.asked
    path.entered.clear()
    path.answering.clear()

    for _ in range(4):
        poll = asyncio.create_task(registry.reload_if_changed())
        assert await asyncio.to_thread(path.entered.wait, 10)
        await clock.advance(10)
        assert await outcome_of(poll) is False

    assert path.asked == asked_before + 1
    assert registry.authenticate(FIRST_KEY).status is KeyStatus.VALID
    failed = telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert [event.fields for event in failed] == [{"error_type": "TimeoutError"}]

    path.answering.set()
    write(path, clients(voice("kitchen-node", SECOND_HASH), serial=2))
    assert await registry.reload_if_changed() is True
    assert registry.authenticate(FIRST_KEY).status is KeyStatus.UNKNOWN


async def test_a_forced_reload_of_a_silent_source_raises_the_ports_error(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = ScriptedSource(elm_clients())
    source.hang = True
    registry = KeyRegistry(source, clock, telemetry)

    reload = asyncio.create_task(registry.reload())
    await clock.advance(10)

    with pytest.raises(KeySourceError):
        await outcome_of(reload)


async def test_a_cancelled_reload_cleans_up_and_leaves_the_registry_usable(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    source = ScriptedSource(elm_clients())
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    source.hang = True

    reload = asyncio.create_task(registry.reload())
    await clock.settle()
    reload.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reload

    assert source.cancelled == 1
    assert clock.sleepers == 0
    assert telemetry.events_named(LogEvent.KEYS_LOAD_FAILED) == []
    source.hang = False
    source.edit(without_the_kitchen())
    assert await registry.reload_if_changed() is True


async def test_loads_are_serialised_so_a_slow_old_read_cannot_overwrite_a_newer_document(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    gate = asyncio.Event()
    old, new = elm_clients(), without_the_kitchen(serial=4)

    class SlowFirstRead(ScriptedSource):
        async def load(self) -> ClientsDocument:
            self.loads += 1
            document = self.document  # what the file held when THIS read began
            if self.loads == 1:
                await gate.wait()
            return document

    source = SlowFirstRead(old)
    registry = KeyRegistry(source, clock, telemetry)

    slow = asyncio.create_task(registry.reload())
    await clock.settle()
    source.edit(new)
    fast = asyncio.create_task(registry.reload())
    await clock.settle()
    gate.set()
    await asyncio.gather(slow, fast)

    assert registry.serial == 4
    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN

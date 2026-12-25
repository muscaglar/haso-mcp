"""What the container does over time: start-up, the revocation trigger, and the ordered shutdown."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Coroutine, Iterable
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import (
    CONTRACT_VERSION,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallService,
    ClientId,
    ClientsDocument,
    key_hash,
)
from haso_house.executor import Executor
from haso_house.house_model import HouseModel
from haso_house.ports import AuditWriteError, ConfigSource, LogEvent, LogLevel, MetricName
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    InMemoryAuditSink,
    InMemoryOutboxStore,
    elm_clients,
)
from haso_house.testing import Elm as ElmIds
from haso_house.witness import WitnessWatcher
from haso_mcp import __version__
from haso_mcp.asgi import BackgroundServiceError
from haso_mcp.config import ConfigError
from haso_mcp.voice_server import BusOutboxCue
from tests.app.harness import (
    KITCHEN_LIGHT_ON,
    Elm,
    Running,
    act_request,
    calls_of,
    send_hangup,
)

ELM_CLIENTS_FILE = Path(__file__).parents[1] / "fixtures" / "elm_clients.yaml"
RELOAD_S = 5.0
"""The default `clients_reload_s`: how long a revocation may take."""


def clients_without(*gone: str, serial: int) -> ClientsDocument:
    """Elm's clients.yaml after its owner deleted the entries of `gone` and raised the serial."""
    elm = elm_clients()
    kept = tuple(entry for entry in elm.entries if entry.client.client_id not in gone)
    return dataclasses.replace(elm, serial=serial, entries=kept)


def config_records(elm: Elm) -> list[tuple[AuditEvent | None, int | None]]:
    return [(record.event, record.serial) for record in elm.audit.of_kind(AuditKind.CONFIG)]


async def key_status(running: Running, key: str = KITCHEN_NODE_KEY) -> int:
    """The HTTP status a voice node's key gets on the voice mount right now."""
    async with running.http(key) as http:
        return (await http.post("/voice/mcp", **act_request(KITCHEN_LIGHT_ON))).status_code


async def test_a_start_up_puts_the_configuration_on_record_and_says_it_is_serving(
    running: Running,
) -> None:
    telemetry = running.elm.telemetry

    (loaded,) = telemetry.events_named(LogEvent.CONFIG_LOADED)
    (started,) = telemetry.events_named(LogEvent.SERVER_STARTED)
    assert loaded.fields == {"mode": "standalone", "policy_serial": 7, "clients_serial": 3}
    assert started.fields == {
        "mode": "standalone",
        "version": __version__,
        "contract": CONTRACT_VERSION,
        "mounts": ["voice", "operator"],
    }
    assert telemetry.last(MetricName.CONTRACT_VERSION) == CONTRACT_VERSION
    assert config_records(running.elm) == [
        (AuditEvent.CLIENTS_LOADED, 3),
        (AuditEvent.POLICY_LOADED, 7),
    ]


async def test_a_key_an_earlier_run_saw_taken_out_is_refused_by_the_next_one(
    tmp_path: Path,
) -> None:
    # The real files: clients.yaml, and what the server remembers of it in its `data_dir`.
    clients_file = tmp_path / "clients.yaml"
    whole = ELM_CLIENTS_FILE.read_text()
    without = whole.replace("serial: 3", "serial: 4").replace(
        str(key_hash(LOUNGE_NODE_KEY)), str(key_hash("the-lounge-has-a-new-key"))
    )
    answered: list[int] = []
    for written in (whole, without, whole.replace("serial: 3", "serial: 5")):
        clients_file.write_text(written)
        elm = Elm()
        overrides = dataclasses.replace(elm.overrides(), key_source=None)
        running = await Running.start(elm, elm.container(tmp_path, overrides))
        answered.append(await key_status(running, LOUNGE_NODE_KEY))
        await running.stop()

    assert answered == [200, 401, 401]
    (kept_out,) = elm.telemetry.events_named(LogEvent.KEYS_KEPT_OUT)
    assert kept_out.fields == {"key_owner": "lounge-node", "serial": 5}


async def test_every_poll_revokes_what_was_deleted_and_a_quiet_one_does_nothing(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    elm = running.elm
    streams_ended = calls_of(monkeypatch, BusOutboxCue, "end_streams")
    assert await key_status(running) == 200
    quiet = (elm.key_source.loads, config_records(elm))

    await elm.clock.advance(2 * RELOAD_S)  # two polls of a document nobody touched
    assert (elm.key_source.loads, config_records(elm)) == quiet
    assert not streams_ended

    elm.key_source.replace(clients_without("kitchen-node", serial=4))
    await elm.clock.advance(RELOAD_S)
    assert await key_status(running) == 401
    assert config_records(elm)[-1] == (AuditEvent.CLIENTS_LOADED, 4)
    assert len(streams_ended) == 1, "open listen streams end; a node that still may listens again"

    assert await key_status(running, LOUNGE_NODE_KEY) == 200
    elm.key_source.replace(clients_without("kitchen-node", "lounge-node", serial=5))
    await elm.clock.advance(RELOAD_S)
    assert await key_status(running, LOUNGE_NODE_KEY) == 401, "the watcher polls on, for ever"
    assert config_records(elm)[-1] == (AuditEvent.CLIENTS_LOADED, 5)


async def test_a_reload_lets_go_of_the_nodes_it_changed_and_of_no_other(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    elm, let_go = running.elm, list[list[str]]()

    def end_streams(_: BusOutboxCue, nodes: Iterable[ClientId]) -> None:
        let_go.append(sorted(nodes))

    monkeypatch.setattr(BusOutboxCue, "end_streams", end_streams)

    send_hangup()
    await elm.clock.settle()
    elm.key_source.replace(clients_without("kitchen-node", serial=4))
    await elm.clock.advance(RELOAD_S)

    assert let_go == [[], ["kitchen-node"]], "the lounge keeps its connection"


async def test_the_poll_runs_as_often_as_the_settings_say(elm: Elm, tmp_path: Path) -> None:
    running = await Running.start(elm, elm.container(tmp_path, clients_reload_s=1.0))

    elm.key_source.replace(clients_without("kitchen-node", serial=4))
    await elm.clock.advance(1.0)

    assert await key_status(running) == 401
    await running.stop()


async def test_one_hangup_signal_is_exactly_one_reload_changed_or_not(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `systemctl reload`. A hangup the watcher never forgets would re-read clients.yaml, write an
    # audit record and cut every node's listen stream on each turn of the loop, for ever.
    elm = running.elm
    streams_ended = calls_of(monkeypatch, BusOutboxCue, "end_streams")

    def reloads() -> tuple[int, int, int]:
        on_record = config_records(elm).count((AuditEvent.CLIENTS_LOADED, 3))
        return elm.key_source.loads, on_record, len(streams_ended)

    assert reloads() == (1, 1, 0), "the start-up's own load"

    send_hangup()
    for _ in range(5):  # no virtual time passes: this is not the poll
        await elm.clock.settle()
    await elm.clock.advance(RELOAD_S - 1.0)  # nor is the next poll due yet
    assert reloads() == (2, 2, 1)

    send_hangup()
    for _ in range(5):
        await elm.clock.settle()
    assert reloads() == (3, 3, 2), "the watcher went back to waiting, and hears the next one"


async def test_a_reload_that_fails_keeps_the_document_and_the_watcher(running: Running) -> None:
    elm = running.elm
    elm.key_source.failing = True
    send_hangup()
    await elm.clock.settle()
    assert elm.telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)
    assert await key_status(running) == 200, "the previous document stays in force"

    elm.key_source.failing = False
    elm.key_source.replace(clients_without("kitchen-node", serial=4))
    await elm.clock.advance(RELOAD_S)

    assert await key_status(running) == 401, "the watcher outlived the failure"


class HungAudit(InMemoryAuditSink):
    """An audit sink whose disk never answers."""

    async def record(self, record: AuditRecord) -> None:
        await asyncio.Event().wait()


class FailingAudit(InMemoryAuditSink):
    async def record(self, record: AuditRecord) -> None:
        raise AuditWriteError("the disk is full")


class BrokenAudit(InMemoryAuditSink):
    """A sink with a bug: it raises what the port does not declare."""

    async def record(self, record: AuditRecord) -> None:
        raise ValueError("a bug in the sink")


@pytest.mark.parametrize(
    ("sink", "own_reports"),
    [(HungAudit, ["TimeoutError"] * 2), (FailingAudit, []), (BrokenAudit, ["ValueError"] * 2)],
)
async def test_a_config_record_that_cannot_be_written_never_holds_the_start_up(
    tmp_path: Path, sink: type[InMemoryAuditSink], own_reports: list[str]
) -> None:
    elm = Elm(audit=sink())
    serving = asyncio.create_task(elm.container(tmp_path).run())

    for _ in range(2):  # one bounded wait per record: clients_loaded, policy_loaded
        await elm.clock.advance(2.0)

    assert elm.telemetry.events_named(LogEvent.SERVER_STARTED)
    # A write that FAILED was reported by the sink; one that was given up on or that broke, here.
    given_up = elm.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert [event.fields for event in given_up] == [
        {"kind": AuditKind.CONFIG, "error_type": error_type} for error_type in own_reports
    ]
    assert elm.telemetry.total(MetricName.AUDIT_WRITE_FAILURES) == len(own_reports)
    serving.cancel()
    await asyncio.gather(serving, return_exceptions=True)


async def test_no_audit_sink_can_end_the_revocation_watcher(tmp_path: Path) -> None:
    elm = Elm(audit=BrokenAudit())
    running = await Running.start(elm, elm.container(tmp_path))
    assert await key_status(running, LOUNGE_NODE_KEY) == 200

    for serial, gone in ((4, ["kitchen-node"]), (5, ["kitchen-node", "lounge-node"])):
        elm.key_source.replace(clients_without(*gone, serial=serial))
        await elm.clock.advance(RELOAD_S)

    assert await key_status(running, LOUNGE_NODE_KEY) == 401, "revoked after the record broke"
    assert not running.serving.done()
    await running.stop()


@pytest.mark.parametrize(
    ("broken", "source"),
    [("key_source", ConfigSource.CLIENTS_FILE), ("outbox_store", ConfigSource.SETTINGS_FILE)],
)
async def test_a_start_up_that_cannot_load_its_files_is_a_config_error_and_starts_nothing(
    elm: Elm, tmp_path: Path, broken: str, source: ConfigSource
) -> None:
    store = InMemoryOutboxStore()
    overrides = dataclasses.replace(elm.overrides(), outbox_store=store)
    (elm.key_source if broken == "key_source" else store).failing = True

    served = await Running.start(elm, elm.container(tmp_path, overrides))

    with pytest.raises(ConfigError) as refused:
        await served.serving
    assert refused.value.source is source
    assert refused.value.__cause__ is None
    assert not elm.telemetry.events_named(LogEvent.SERVER_STARTED)
    assert asyncio.all_tasks() == {asyncio.current_task()}, "nothing was started"


async def test_a_server_that_ends_with_an_error_of_its_own_ends_run_with_it(
    elm: Elm, tmp_path: Path
) -> None:
    async def address_in_use(_app: object) -> None:
        raise OSError("address already in use")

    overrides = dataclasses.replace(elm.overrides(), serve=address_in_use)

    with pytest.raises(OSError, match="address already in use"):
        await elm.container(tmp_path, overrides).run()


@pytest.mark.parametrize(
    ("content", "tidying_fails", "reported"),
    [
        (b'\n{"op": "put"\n', False, {"lines": 1, "tidied": True}),
        (b'{"op": "discard", "item_id": "long-gone"}\n', True, {"lines": 0, "tidied": False}),
    ],
    ids=["an-unreadable-line", "readable-but-not-tidied"],
)
async def test_an_outbox_file_in_need_of_repair_is_reported_once_it_has_loaded(
    elm: Elm, tmp_path: Path, content: bytes, tidying_fails: bool, reported: dict[str, object]
) -> None:
    (tmp_path / "outbox.jsonl").write_bytes(content)
    if tidying_fails:
        (tmp_path / "outbox.jsonl.tmp").mkdir()  # where the store writes the tidied file
    with_the_real_store = dataclasses.replace(elm.overrides(), outbox_store=None)

    served = await Running.start(elm, elm.container(tmp_path, with_the_real_store))

    (repaired,) = elm.telemetry.events_named(LogEvent.OUTBOX_STORE_REPAIRED)
    assert repaired.fields == reported
    await served.stop()


def _recording(order: list[str], name: str) -> Callable[[Any], Coroutine[Any, Any, None]]:
    async def run(_self: Any) -> None:
        order.append(f"start {name}")
        try:
            await asyncio.Event().wait()
        finally:
            order.append(f"stop {name}")

    return run


async def test_shutdown_drains_the_executor_then_stops_the_services_newest_first(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    async def drained(_self: Executor) -> None:
        order.append("executor drained")

    monkeypatch.setattr(HouseModel, "run", _recording(order, "house-model"))
    monkeypatch.setattr(WitnessWatcher, "run", _recording(order, "witness-watcher"))
    monkeypatch.setattr(Executor, "aclose", drained)
    cue_closed = calls_of(monkeypatch, BusOutboxCue, "close")
    served = await Running.start(elm, elm.container(tmp_path))
    await elm.clock.settle()

    await served.stop()

    assert order == [
        "start house-model",
        "start witness-watcher",
        "executor drained",
        "stop witness-watcher",
        "stop house-model",
    ]
    assert cue_closed, "open listen streams are ended, or they hold the HTTP server's exit"
    assert asyncio.all_tasks() == {asyncio.current_task()}, "shutdown left a task running"


async def hang_up_mid_run(running: Running) -> None:
    """The kitchen node asks for its light, and hangs up while Home Assistant is still at it."""
    running.elm.link.hold(CallService)
    async with running.http(KITCHEN_NODE_KEY) as http:
        calling = asyncio.ensure_future(http.post("/voice/mcp", **act_request(KITCHEN_LIGHT_ON)))
        await running.elm.clock.settle()
        asked = running.elm.link.asked
        assert any(isinstance(request, CallService) for request in asked), "the run began"
        calling.cancel()
        await asyncio.gather(calling, return_exceptions=True)


async def test_a_run_whose_caller_hung_up_completes_and_is_audited_before_shutdown_returns(
    running: Running,
) -> None:
    elm = running.elm
    await hang_up_mid_run(running)

    stopping = asyncio.ensure_future(running.stop())
    await elm.clock.settle()
    assert not stopping.done(), "shutdown waits for the run it shielded"
    elm.link.release(CallService)  # the link is still up, so the house can still answer
    await asyncio.wait_for(stopping, 5.0)

    state = elm.house.state_of(ElmIds.kitchen_ceiling)
    assert state is not None
    assert state.state == "on"
    (execution,) = elm.audit.of_kind(AuditKind.EXECUTION)
    assert execution.entity_ids == (ElmIds.kitchen_ceiling,)
    names = [event.event for event in elm.telemetry.events]
    assert names.index(LogEvent.SERVER_STOPPING) < names.index(LogEvent.EXECUTOR_FINISHED)


async def test_an_impatient_second_cancellation_still_leaves_nothing_running(
    running: Running,
) -> None:
    elm = running.elm
    await hang_up_mid_run(running)
    running.serving.cancel()
    await elm.clock.settle()
    assert not running.serving.done(), "the shutdown is draining the shielded run"

    running.serving.cancel()  # a second Ctrl-C, or a supervisor that ran out of patience
    await asyncio.gather(running.serving, return_exceptions=True)
    await elm.clock.settle()

    assert asyncio.all_tasks() == {asyncio.current_task()}, "a service outlived the shutdown"


@pytest.mark.parametrize(
    ("ha_url", "warned"),
    [
        ("ws://homeassistant.invalid:8123/api/websocket", 1),
        ("wss://homeassistant.invalid/api/websocket", 0),
        ("ws://127.0.0.1:8123/api/websocket", 0),
    ],
)
async def test_a_token_allowed_to_cross_the_network_unencrypted_is_still_warned_about_at_start_up(
    elm: Elm, tmp_path: Path, ha_url: str, warned: int
) -> None:
    # Without `ha_allow_cleartext` the settings are refused: tests/routes_config pins that.
    container = elm.container(tmp_path, ha_url=ha_url, ha_allow_cleartext=True)
    served = await Running.start(elm, container)

    assert len(elm.telemetry.events_named(LogEvent.HA_LINK_CLEARTEXT)) == warned
    await served.stop()


@pytest.mark.parametrize(
    ("mode", "warned"),
    [(0o700, False), (0o750, False), (0o770, True), (0o702, True)],
    ids=["owner-only", "group-reads", "group-writes", "others-write"],
)
async def test_a_notes_directory_that_others_can_write_is_warned_of_once_and_never_refused(
    elm: Elm, tmp_path: Path, mode: int, warned: bool
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    notes.chmod(mode)
    household = tmp_path / "household.yaml"
    household.write_text(f"notes: {{directory: {notes}}}")

    served = await Running.start(elm, elm.container(tmp_path, household_file=household))

    said = elm.telemetry.events_named(LogEvent.HOUSEHOLD_NOTES_SHARED_DIRECTORY)
    # No field at all: the event names no path.
    assert [(event.level, event.fields) for event in said] == (
        [(LogLevel.WARNING, {})] if warned else []
    )
    assert elm.telemetry.events_named(LogEvent.SERVER_STARTED), "it starts either way"
    await served.stop()


async def _crash(_self: HouseModel) -> None:
    raise RuntimeError("a bug in the mirror, quoting light.kitchen_ceiling")


async def _return(_self: HouseModel) -> None:
    return


@pytest.mark.parametrize(("ending", "said"), [(_crash, "RuntimeError"), (_return, "it returned")])
async def test_a_service_that_ends_on_its_own_ends_the_serving_with_an_error(
    elm: Elm,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ending: Callable[[HouseModel], Coroutine[Any, Any, None]],
    said: str,
) -> None:
    monkeypatch.setattr(HouseModel, "run", ending)

    served = await Running.start(elm, elm.container(tmp_path))

    with pytest.raises(BackgroundServiceError) as stopped:  # nobody cancelled `run`
        await asyncio.wait_for(served.serving, 5.0)
    assert str(stopped.value) == f"haso-house-model ended on its own ({said})"
    (crashed,) = elm.telemetry.events_named(LogEvent.SERVER_SERVICE_CRASHED)
    assert crashed.fields["task"] == "haso-house-model", "a class is said, never the message"
    assert crashed.fields["error_type"] in {"RuntimeError", "Returned"}
    where = crashed.fields["where"]
    assert where is None if ending is _return else ":_crash:" in str(where), "where it rose"
    assert elm.telemetry.events_named(LogEvent.SERVER_STOPPING), "the app was shut down first"
    assert elm.server.answers[-1] == "lifespan.shutdown.complete"
    assert asyncio.all_tasks() == {asyncio.current_task()}, "the others were stopped"

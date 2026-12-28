"""`haso-mcp keys`: undoing, on the machine, what a file cannot undo; and which file is in force.

And the rule of every command that writes for the server: never as root, whose files the server's
own user could not touch again.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from haso_house.audit import AUDIT_FILE, JsonlAuditLog
from haso_house.domain import AuditEvent, AuditKind, AuditRecord
from haso_house.keys import KEY_MEMORY_FILE, KeyMemory, read_known_keys
from haso_house.testing import (
    FakeClock,
    RecordingTelemetry,
    client_entry,
    clients_document,
    kitchen_node,
    lounge_node,
)
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

KITCHEN = client_entry(kitchen_node(), "kitchen-key", "kitchen-next-key")
LOUNGE = client_entry(lounge_node(), "lounge-key")


async def _lounge_deleted(root: Path) -> Path:
    """What a server leaves in its `data_dir` when a file put the lounge's entry out."""
    path = root / KEY_MEMORY_FILE
    memory = KeyMemory(FakeClock(), path)
    await memory.admit(clients_document(KITCHEN, LOUNGE, serial=8))
    await memory.admit(clients_document(KITCHEN, serial=9))
    return path


async def test_the_list_says_whose_keys_were_taken_out_and_when_and_no_hash(
    haso: CommandLine,
) -> None:
    await _lounge_deleted(haso.root)

    ended = await haso("keys", "list")

    assert (ended.code, ended.err) == (cli.EXIT_OK, "")
    assert ended.out == (
        "lounge-node  a key taken out 2026-03-02 08:00 UTC, by the file with serial 9\n"
    )


async def test_a_directory_no_server_wrote_in_does_not_read_like_nothing_taken_out(
    haso: CommandLine,
) -> None:
    ended = await haso("keys", "list")

    assert (ended.code, ended.out) == (cli.EXIT_OK, "")
    assert str(haso.root / KEY_MEMORY_FILE) in ended.err


async def test_a_key_given_back_works_again_once_the_server_reads_its_files(
    haso: CommandLine,
) -> None:
    path = await _lounge_deleted(haso.root)

    ended = await haso("keys", "give-back", "lounge-node")

    assert (ended.code, ended.err) == (cli.EXIT_OK, "")
    assert ended.out.startswith("1 key given back.")
    back = await KeyMemory(FakeClock(), path).admit(clients_document(KITCHEN, LOUNGE, serial=9))
    assert back.refused == ()


async def test_a_client_that_lost_no_key_is_exit_one(haso: CommandLine) -> None:
    await _lounge_deleted(haso.root)

    ended = await haso("keys", "give-back", "kitchen-node", "a-made-up-one")

    assert (ended.code, ended.out) == (1, "")


async def test_a_damaged_memory_is_exit_two_and_is_left_as_it_is(haso: CommandLine) -> None:
    path = haso.root / KEY_MEMORY_FILE
    path.write_text('{"format": 1, "in_force": "a line of the file')

    listed = await haso("keys", "list")
    given = await haso("keys", "give-back", "lounge-node")

    assert [listed.code, given.code] == [cli.EXIT_UNUSABLE] * 2
    assert "a line of the file" not in listed.err + given.err
    assert path.read_text().endswith("a line of the file")


@pytest.mark.parametrize(
    "command", [("keys", "give-back", "lounge-node"), ("scenes", "delete", "sc-1")]
)
@pytest.mark.usefixtures("run_by_root")
async def test_root_is_told_to_run_a_command_that_writes_as_the_servers_user(
    haso: CommandLine, command: tuple[str, ...]
) -> None:
    await _lounge_deleted(haso.root)
    scenes = haso.root / "agent_scenes.json"
    scenes.write_text(json.dumps({"format": 1, "scenes": []}))
    before = {each.name: each.stat().st_mtime_ns for each in haso.root.iterdir()}

    ended = await haso(*command)

    assert ended.code == cli.EXIT_UNUSABLE
    assert "not as root" in ended.err and "sudo -u " in ended.err
    assert {each.name: each.stat().st_mtime_ns for each in haso.root.iterdir()} == before


async def test_a_command_that_evaluates_takes_no_key_out(haso: CommandLine) -> None:
    # The real clients.yaml: an owner tries out a file, and the server must not learn from it.
    elm = Path(__file__).parents[1] / "fixtures" / "elm_clients.yaml"
    (haso.root / "clients.yaml").write_bytes(elm.read_bytes())
    haso.clients_from_file = haso.audit_from_file = True

    ended = await haso("lint")

    assert ended.code == cli.EXIT_OK
    assert read_known_keys(haso.root / KEY_MEMORY_FILE) is None
    assert not (haso.root / AUDIT_FILE).exists()


# ------------------------------------------------------------------- which clients.yaml is in force


async def _server_loaded(haso: CommandLine, *loads: tuple[int, timedelta]) -> None:
    """The trail of a server that loaded a clients.yaml of each serial, that long ago."""
    log = JsonlAuditLog(haso.root / AUDIT_FILE, RecordingTelemetry(), clock=haso.clock)
    for serial, ago in loads:
        at, event = haso.clock.now() - ago, AuditEvent.CLIENTS_LOADED
        await log.record(AuditRecord(at=at, kind=AuditKind.CONFIG, event=event, serial=serial))
        await log.record(
            AuditRecord(at=at, kind=AuditKind.CONFIG, event=AuditEvent.POLICY_LOADED, serial=2)
        )


def _on_disk(haso: CommandLine, text: str) -> None:
    haso.clients_from_file = True
    (haso.root / "clients.yaml").write_text(text, encoding="utf-8")


ONE_KEY = f"""
serial: 9
clients:
  - {{id: laptop, kind: operator, scopes: [operator:read], keys: [{{sha256: "{"ab" * 32}"}}]}}
"""


@pytest.mark.parametrize(
    ("loads", "since"),
    [
        ([(8, timedelta(hours=2)), (9, timedelta(minutes=1))], "2026-03-02 07:59"),
        ([(8, timedelta(days=90)), (9, timedelta(days=60))], "2026-01-01 08:00"),
    ],
    ids=["edited-just-now", "edited-months-ago"],
)
async def test_the_file_a_server_loaded_last_is_the_one_in_force(
    haso: CommandLine, loads: list[tuple[int, timedelta]], since: str
) -> None:
    await _server_loaded(haso, *loads)
    _on_disk(haso, ONE_KEY)
    haso.link.disconnect()  # offline: it asks the house nothing

    ended = await haso("keys", "in-force")

    assert (ended.code, ended.err) == (cli.EXIT_OK, "")
    assert ended.out.startswith(f"in force: serial 9, loaded {since} UTC\n")
    assert "serial 9 too" in ended.out
    assert "ab" * 32 not in ended.out


async def test_an_edit_no_server_has_loaded_yet_is_exit_1_and_says_not_in_force(
    haso: CommandLine,
) -> None:
    await _server_loaded(haso, (8, timedelta(minutes=5)))
    _on_disk(haso, ONE_KEY)

    ended = await haso("keys", "in-force")

    assert (ended.code, ended.err) == (cli.EXIT_FINDINGS, "")
    in_force, on_disk = ended.out.splitlines()
    assert in_force == "in force: serial 8, loaded 2026-03-02 07:55 UTC"
    assert on_disk.startswith("NOT in force: the clients.yaml on disk, which has serial 9")


async def test_a_file_cut_short_leaves_the_lost_key_in_force_and_the_command_says_so(
    haso: CommandLine,
) -> None:
    # A phone lost at night, and a slip in the YAML: the file of before stays in force, on purpose.
    await _server_loaded(haso, (8, timedelta(minutes=5)))
    _on_disk(haso, ONE_KEY[: ONE_KEY.index("ab") + 9])

    ended = await haso("keys", "in-force")

    assert ended.code == cli.EXIT_UNUSABLE
    assert ended.out == "in force: serial 8, loaded 2026-03-02 07:55 UTC\n"
    unread, meaning = ended.err.splitlines()
    assert unread.startswith(f"haso-mcp: {haso.root / 'clients.yaml'}: not valid YAML")
    assert "serial 8 stays in force, with every key in it" in meaning
    assert "abab" not in ended.err


async def test_a_trail_that_names_no_loaded_file_does_not_read_like_nothing_in_force(
    haso: CommandLine,
) -> None:
    _on_disk(haso, ONE_KEY)

    ended = await haso("keys", "in-force")

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert str(haso.root / AUDIT_FILE) in ended.err
    assert ended.err.count("\n") == 1
    assert list(haso.root.iterdir()) == [haso.root / "clients.yaml"], "it only reads"


async def test_a_trail_that_cannot_be_read_is_one_line_and_exit_2(haso: CommandLine) -> None:
    (haso.root / AUDIT_FILE).mkdir()

    ended = await haso("keys", "in-force")

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: audit.jsonl could not be read: ")


def test_whoever_looks_for_it_finds_it_in_the_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.parse(["--help"])

    assert "in force" in " ".join(capsys.readouterr().out.split())

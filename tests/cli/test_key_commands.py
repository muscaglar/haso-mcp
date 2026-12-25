"""`haso-mcp keys list` and `keys give-back`: undoing, on the machine, what a file cannot undo.

And the rule of every command that writes for the server: never as root, whose files the server's
own user could not touch again.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from haso_house.audit import AUDIT_FILE
from haso_house.keys import KEY_MEMORY_FILE, KeyMemory, read_known_keys
from haso_house.testing import (
    FakeClock,
    client_entry,
    clients_document,
    kitchen_node,
    lounge_node,
)
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

KITCHEN = client_entry(kitchen_node(), "kitchen-key", "kitchen-next-key")
LOUNGE = client_entry(lounge_node(), "lounge-key")
SOMEBODY_ELSE = 65534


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
async def test_root_is_told_to_run_a_command_that_writes_as_the_servers_user(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    await _lounge_deleted(haso.root)
    scenes = haso.root / "agent_scenes.json"
    scenes.write_text(json.dumps({"format": 1, "scenes": []}))
    if os.geteuid() == 0:  # a test run by root owns its directory: it is given away
        os.chown(haso.root, SOMEBODY_ELSE, SOMEBODY_ELSE)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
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

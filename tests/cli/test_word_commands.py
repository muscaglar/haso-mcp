"""`haso-mcp forget-words ID`: a person's own words leave the trail, on the machine, at once."""

from __future__ import annotations

import os

import pytest

from haso_house.audit import AUDIT_FILE
from haso_mcp.app import cli
from tests.audit_log import disk
from tests.audit_log.disk import as_line
from tests.audit_log.test_forget_words import said
from tests.cli.conftest import CommandLine


async def test_the_words_of_the_clients_named_go_and_the_answer_says_from_how_many_records(
    haso: CommandLine,
) -> None:
    trail = haso.root / AUDIT_FILE
    clients = ("phone-ana", "kitchen-node", "phone-ben")
    disk.write(trail, *(as_line(said(at, client)) for at, client in enumerate(clients)))

    ended = await haso("forget-words", "phone-ana", "phone-ben")

    assert (ended.code, ended.err) == (cli.EXIT_OK, "")
    assert ended.out.startswith("2 records hold no words any more.")
    assert ["text" in line for line in disk.lines_of(trail)] == [False, True, False]


async def test_an_id_with_no_words_on_the_trail_is_exit_one_and_says_where_it_looked(
    haso: CommandLine,
) -> None:
    ended = await haso("forget-words", "phone-anna")

    assert (ended.code, ended.out) == (1, "")
    assert str(haso.root / AUDIT_FILE) in ended.err


async def test_root_is_sent_to_the_servers_user_and_nothing_is_rewritten(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    trail = haso.root / AUDIT_FILE
    disk.write(trail, as_line(said(1, "phone-ana")))
    before = trail.read_bytes()
    if os.geteuid() == 0:
        os.chown(haso.root, 65534, 65534)
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    ended = await haso("forget-words", "phone-ana")

    assert ended.code == cli.EXIT_UNUSABLE
    assert "not as root" in ended.err
    assert trail.read_bytes() == before

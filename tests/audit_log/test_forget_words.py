"""What people said leaves the log, the digest with it; who did what to the house stays."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import IO, Any, cast

import pytest

from haso_house.audit import JsonlAuditLog, forget_words
from haso_house.domain import AuditKind, AuditRecord, ClientId
from haso_house.ports import AuditWriteError
from haso_house.testing import ELM_EPOCH, FakeClock, RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.disk import as_line, complete_record, numbered
from tests.audit_log.rig import at_fsync

SAID = "do I have a doctor on Friday"
DIGEST = "b" * 64


def said(number: int, client: str = "kitchen-node", text: str | None = SAID) -> AuditRecord:
    """A numbered call in which somebody said something; with no `text`, a miss: a digest only."""
    call = numbered(number, AuditKind.TOOL_CALL)
    return replace(call, client_id=ClientId(client), text=text, text_digest=DIGEST)


def everything_in(directory: Path) -> bytes:
    """What anybody finds who reads every file there is, hidden ones and copies too."""
    return b"".join(path.read_bytes() for path in sorted(directory.iterdir()) if path.is_file())


def once(do: Callable[[], None]) -> Callable[[], None]:
    """`do` the first time only: what it does may itself come by the same point."""
    turns = iter([do])

    def first() -> None:
        for turn in turns:
            turn()

    return first


def test_old_words_and_their_digest_go_and_who_did_what_stays(log_path: Path) -> None:
    older = log_path.with_name("audit.1.jsonl")
    disk.write(older, as_line(said(1)), as_line(numbered(2)), as_line(said(3, text=None)))
    disk.write(log_path, as_line(replace(complete_record(), at=ELM_EPOCH)), as_line(said(50)))
    older.chmod(0o640)
    os.utime(older, (1_000_000, 1_000_000))
    before = {path: disk.lines_of(path) for path in (older, log_path)}

    records = forget_words(log_path, before=ELM_EPOCH + timedelta(seconds=50))

    assert records == 3, "the call, the miss, and the first of the current file"
    for path, lines in before.items():
        assert [
            set(was) - set(now) for was, now in zip(lines, disk.lines_of(path), strict=True)
        ] == (
            [{"text", "text_digest"}, set(), {"text_digest"}]
            if path == older
            else [{"text", "text_digest"}, set()]
        )
        for was, now in zip(lines, disk.lines_of(path), strict=True):
            assert now.items() <= was.items(), "nothing else of a line changes"
    assert disk.mode(older) == 0o640
    assert older.stat().st_mtime == 1_000_000, "rotating says by it how far back the trail goes"


def test_one_client_is_taken_at_its_word_and_the_others_keep_theirs(log_path: Path) -> None:
    disk.write(log_path, *map(as_line, (said(1, "phone-ana"), said(2), said(3, "phone-ana"))))

    assert forget_words(log_path, clients={"phone-ana"}) == 2

    assert ["text" in line for line in disk.lines_of(log_path)] == [False, True, False]
    assert forget_words(log_path, clients={"phone-ana"}) == 0


def test_a_file_with_nothing_to_take_out_is_not_written_again(log_path: Path) -> None:
    disk.write(log_path, as_line(said(1)), as_line(numbered(2)))
    before = log_path.stat()

    assert forget_words(log_path, before=ELM_EPOCH) == 0

    assert os.path.samestat(log_path.stat(), before)
    assert disk.audit_files(log_path) == ["audit.jsonl"]


@pytest.mark.parametrize("keep_files", [2, 0])
def test_a_record_written_and_a_file_rotated_meanwhile_are_neither_lost_nor_brought_back(
    log_path: Path, monkeypatch: pytest.MonkeyPatch, keep_files: int
) -> None:
    whole = b"".join(as_line(said(number)) for number in (1, 2))
    disk.write(log_path, whole)
    telemetry, clock = RecordingTelemetry(), FakeClock()
    appending = JsonlAuditLog(log_path, telemetry, clock=clock)
    rotating = JsonlAuditLog(
        log_path, telemetry, clock=clock, max_bytes=len(whole), keep_files=keep_files
    )

    def the_house_goes_on() -> None:
        assert not disk.is_locked(log_path), "no action waits for the copy to be made"
        directory = os.open(log_path.parent, os.O_RDONLY)
        with pytest.raises(BlockingIOError):  # a second pass does, or one would undo the other
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(directory)
        asyncio.run(appending.record(numbered(3)))
        asyncio.run(rotating.record(numbered(4)))

    at_fsync(monkeypatch, once(the_house_goes_on))
    forget_words(log_path, clients={"kitchen-node"})

    assert disk.numbers_in(log_path) == [4]
    kept = log_path.with_name("audit.1.jsonl")
    assert disk.exists(kept) is bool(keep_files)
    if keep_files:
        assert disk.numbers_in(kept) == [1, 2, 3]
    assert SAID.encode() not in everything_in(log_path.parent)


def test_a_torn_line_and_a_date_nobody_can_read_keep_no_words(log_path: Path) -> None:
    undated = {**said(2).to_wire(), "at": "the day before"}
    torn = as_line(said(1))[:-80]
    assert SAID.encode()[:10] in torn
    disk.write(log_path, torn, b"\n", json.dumps(undated).encode(), b"\n", as_line(said(3)), torn)

    assert forget_words(log_path, before=ELM_EPOCH) == 3

    left = log_path.read_bytes().splitlines()
    assert [SAID.encode()[:10] in line for line in left] == [False, False, True, False]
    assert json.loads(left[2]) == said(3).to_wire()


def test_a_disk_that_fails_leaves_the_log_as_it_was_and_no_copy_of_the_words(
    log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk.write(log_path, as_line(said(1)))
    before = log_path.read_bytes()
    at_fsync(monkeypatch, lambda: None, then_fail=OSError(errno.ENOSPC, "a message of the disk"))

    with pytest.raises(AuditWriteError) as failed:
        forget_words(log_path, clients={"kitchen-node"})

    assert str(failed.value) == "audit.jsonl could not be rewritten: OSError"
    assert everything_in(log_path.parent) == before


def test_what_a_pass_that_was_killed_left_behind_goes_with_the_next(log_path: Path) -> None:
    disk.write(log_path, as_line(numbered(1)))
    copy = log_path.with_name(".audit.jsonl.words.tmp")
    disk.write(copy, as_line(said(2)))

    forget_words(log_path, clients={"kitchen-node"})

    assert not disk.exists(copy)


@pytest.mark.parametrize("number", ["20261201", "20261201103000", "1000", "007"])
def test_a_copy_that_was_put_aside_under_a_date_keeps_no_words_either(
    log_path: Path, number: str
) -> None:
    aside = log_path.with_name(f"audit.{number}.jsonl")
    disk.write(aside, as_line(said(1)), as_line(numbered(2)), as_line(said(3)))
    disk.write(log_path, as_line(said(3)), as_line(numbered(4)))
    os.utime(aside, (1_000_000, 1_000_000))

    records = forget_words(log_path, clients={"kitchen-node"})

    assert SAID.encode() not in everything_in(log_path.parent)
    assert DIGEST.encode() not in everything_in(log_path.parent)
    assert records == 2, "the third one stands in both, and is one record"
    assert (disk.numbers_in(aside), disk.numbers_in(log_path)) == ([1, 2, 3], [3, 4])
    assert aside.stat().st_mtime == 1_000_000
    assert forget_words(log_path, clients={"kitchen-node"}) == 0


def test_a_copy_that_cannot_be_read_is_said_and_keeps_no_words_in_the_trail(
    log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The owner copied it as root. Were it read first, the trail would keep its words for it.
    aside = log_path.with_name("audit.20261201.jsonl")
    disk.write(aside, as_line(said(1)))
    disk.write(log_path, as_line(said(1)))
    opens = cast("Callable[..., IO[Any]]", Path.open)

    def not_ours(path: Path, *how: Any, **more: Any) -> IO[Any]:
        if path == aside:
            raise PermissionError(errno.EACCES, "a message of the disk")
        return opens(path, *how, **more)

    with monkeypatch.context() as patched, pytest.raises(AuditWriteError):
        patched.setattr(Path, "open", not_ours)
        forget_words(log_path, clients={"kitchen-node"})

    assert SAID.encode() not in log_path.read_bytes()


def test_a_file_of_another_name_is_left_as_it_is(log_path: Path) -> None:
    # Whoever copies the trail under a name of their own keeps the words: docs/RUNBOOK.md says so.
    others = [log_path.with_name(n) for n in ("audit.old.jsonl", "audit.jsonl.20261201", "o.jsonl")]
    for path in others:
        disk.write(path, as_line(said(1)))
    disk.write(log_path, as_line(said(1)))

    assert forget_words(log_path, clients={"kitchen-node"}) == 1

    assert all(SAID.encode() in path.read_bytes() for path in others)

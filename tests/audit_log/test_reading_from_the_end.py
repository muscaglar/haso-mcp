"""`tail` reads a file backwards, a block of 64 KiB at a time, and never as a whole.

So a line may begin in one block and end in another, a line break may sit on either side of a
block's edge, and a stretch of damage may be far longer than any record. None of that may cost a
record, and none of it may cost more time or memory than the bytes that are there.
"""

from __future__ import annotations

import random
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog
from tests.audit_log import disk
from tests.audit_log.held import sizes_decoded
from tests.audit_log.records import as_line, filling, numbered, numbers

BLOCK = 64 * 1024


async def test_tail_reads_a_large_file_from_its_end_across_block_boundaries(
    log: JsonlAuditLog, log_path: Path
) -> None:
    many = 3000
    disk.write(log_path, *(as_line(numbered(number)) for number in range(1, many + 1)))
    assert disk.size(log_path) > 4 * BLOCK, "the file must span several read blocks"

    assert numbers(await log.tail(5)) == [2996, 2997, 2998, 2999, 3000]
    assert numbers(await log.tail(many + 10)) == list(range(1, many + 1))


async def test_a_line_break_on_either_side_of_a_blocks_edge_is_found(
    log: JsonlAuditLog, log_path: Path
) -> None:
    # Blocks are counted from the END of the file, so the size of the last line decides where
    # the line break before it falls: last in one block, first in the next, or in between.
    for last_line in (BLOCK - 1, BLOCK, BLOCK + 1, 2 * BLOCK, 2 * BLOCK + 1):
        written = [numbered(1), filling(2, 300), filling(3, last_line)]
        disk.write(log_path, *(as_line(record) for record in written))

        assert await log.tail(10) == tuple(written), f"a last line of {last_line} bytes"


async def test_lines_of_every_length_come_back_whole_and_in_order(
    log: JsonlAuditLog, log_path: Path
) -> None:
    lengths = random.Random(7)  # noqa: S311  (not a secret: the same awkward sizes on every run)
    written = [filling(number, lengths.randint(200, 3 * BLOCK)) for number in range(1, 41)]
    disk.write(log_path, *(as_line(record) for record in written))

    assert await log.tail(100) == tuple(written)
    assert await log.tail(7) == tuple(written[-7:])


async def test_the_longest_thing_a_client_could_send_is_still_read_back(
    log: JsonlAuditLog,
) -> None:
    # A request body is capped at 64 KiB, and ASCII-only JSON makes six bytes of a character.
    said = "ü" * (32 * 1024)

    await log.record(numbered(1))
    await log.record(replace(numbered(2), text=said))

    assert [record.text for record in await log.tail(2)] == [None, said]


async def test_a_stretch_of_damage_longer_than_any_record_is_skipped_and_never_put_together(
    log: JsonlAuditLog, log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    damage = b"\0" * (3 * 1024 * 1024)
    disk.write(
        log_path,
        damage,  # at the very start of the file, with no line before it
        b"\n",
        as_line(numbered(1)),
        damage,  # between two records
        b"\n",
        as_line(numbered(2)),
        damage,  # at the end, where a crash left it without a line break
    )

    decoded = sizes_decoded(monkeypatch)

    assert numbers(await log.tail(10)) == [1, 2]
    assert decoded, "lines were decoded"
    assert max(decoded) < len(damage) // 3, "megabytes of damage were joined to be thrown away"

    await log.record(numbered(3))
    assert numbers(await log.tail(10)) == [1, 2, 3], "the log goes on after the damage"

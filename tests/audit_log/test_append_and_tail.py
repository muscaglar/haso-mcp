"""Appending records as JSON lines, and reading the newest ones back from the end of the file."""

from __future__ import annotations

import random
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    ChallengeId,
    ClientId,
    ClientKind,
    DecisionId,
    DecisionOutcome,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    EvidenceKind,
    PolicyHash,
    ReasonCode,
    RequestId,
    SessionId,
    Tier,
)
from haso_house.ports import AuditSink
from haso_house.testing import ELM_EPOCH, FakeClock, RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.disk import as_line, filling, numbered, numbers
from tests.audit_log.rig import sizes_decoded

# ------------------------------------------------------------------------------------------------
# Appending records as JSON lines and reading the newest ones back.
# ------------------------------------------------------------------------------------------------

EXECUTION = AuditRecord(
    at=ELM_EPOCH,
    kind=AuditKind.EXECUTION,
    count=1,
    request_id=RequestId("request-41"),
    client_id=ClientId("kitchen-node"),
    client_kind=ClientKind.VOICE,
    session_id=SessionId("session-1"),
    tool=EntryPoint.ACT,
    status=EnvelopeStatus.PARTIAL,
    reason=ReasonCode.SOME_CALLS_FAILED,
    decision_id=DecisionId("decision-17"),
    outcome=DecisionOutcome.APPROVED,
    tier=Tier.WITNESS,
    entity_ids=(EntityId("cover.lounge_blind"),),
    failed_ids=(EntityId("cover.study_blind"),),
    services=("cover.open_cover",),
    policy_hash=PolicyHash("policy-hash-1"),
    serial=7,
    challenge_id=ChallengeId("challenge-1"),
    evidence_kind=EvidenceKind.ENTITY_EDGE,
    evidence_entity=EntityId("binary_sensor.kitchen_confirm_button"),
    tainted=False,
    wake_word=True,
    text="open the blinds",
    text_digest="0" * 64,
)

LINE_SEPARATOR = chr(0x2028)
HALF_A_SURROGATE = chr(0xD83D)


async def test_the_log_is_an_audit_sink_and_a_record_survives_the_disk(
    log_path: Path, telemetry: RecordingTelemetry
) -> None:
    sink: AuditSink = JsonlAuditLog(log_path, telemetry, clock=FakeClock())

    await sink.record(EXECUTION)

    assert await sink.tail(1) == (EXECUTION,)


async def test_every_record_is_one_json_line_in_its_wire_form(
    log: JsonlAuditLog, log_path: Path
) -> None:
    written = [numbered(1), EXECUTION, numbered(3, AuditKind.AUTH)]

    for record in written:
        await log.record(record)

    assert disk.lines_of(log_path) == [record.to_wire() for record in written]


async def test_a_line_that_was_written_is_never_rewritten(
    log: JsonlAuditLog, log_path: Path
) -> None:
    before = b""

    for number in range(1, 6):
        await log.record(numbered(number))
        after = disk.read(log_path)
        assert after.startswith(before), "earlier bytes changed"
        assert len(after) > len(before)
        before = after


@pytest.mark.parametrize(
    "said",
    [
        "lights on\nand the heating off",
        f"lights on\r\nheating off{LINE_SEPARATOR}please",
        "schalte das Küchenlicht ein",
        f"half a surrogate {HALF_A_SURROGATE} is still written",
    ],
    ids=["newline", "unicode-line-separator", "umlaut", "lone-surrogate"],
)
async def test_nothing_a_person_said_can_split_a_line_or_fail_the_write(
    log: JsonlAuditLog, log_path: Path, said: str
) -> None:
    record = AuditRecord(at=ELM_EPOCH, kind=AuditKind.TOOL_CALL, text=said)

    await log.record(record)
    await log.record(numbered(2))

    assert len(disk.read(log_path).splitlines()) == 2
    assert disk.read(log_path).isascii()
    assert (await log.tail(2))[0].text == said


async def test_tail_returns_the_newest_records_oldest_first(log: JsonlAuditLog) -> None:
    for number in range(1, 6):
        await log.record(numbered(number))

    assert numbers(await log.tail(2)) == [4, 5]
    assert numbers(await log.tail(50)) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("limit", [0, -1])
async def test_tail_of_nothing_is_nothing(log: JsonlAuditLog, limit: int) -> None:
    await log.record(numbered(1))

    assert await log.tail(limit) == ()


async def test_a_log_nobody_wrote_to_is_empty(tmp_path: Path, log: JsonlAuditLog) -> None:
    no_directory_yet = JsonlAuditLog(
        tmp_path / "missing" / "audit.jsonl", RecordingTelemetry(), clock=FakeClock()
    )

    assert await log.tail(10) == ()
    assert await no_directory_yet.tail(10) == ()


async def test_tail_skips_lines_that_are_not_records(log: JsonlAuditLog, log_path: Path) -> None:
    disk.write(
        log_path,
        as_line(numbered(1)),
        b"not json at all\n",
        b"[1, 2]\n",
        b'{"event": "minted"}\n',
        b'{"at": "yesterday", "kind": "decision"}\n',
        b'{"at": "2026-03-02T08:00:00", "kind": "decision"}\n',  # no offset: comparable with none
        as_line(numbered(2)),
        b"\xc3\x28\n",
        b"\n",
        b"[" * 100_000 + b"\n",
    )

    assert numbers(await log.tail(10)) == [1, 2]
    assert numbers(await log.tail(2)) == [1, 2], "a damaged line does not use up the limit"
    assert numbers(await log.tail(1)) == [2]


async def test_a_record_after_a_torn_line_starts_on_a_line_of_its_own(
    log: JsonlAuditLog, log_path: Path
) -> None:
    # A disk that filled up half-way through a write leaves a line without its end.
    disk.write(log_path, as_line(numbered(1)), b'{"at": "2026-03-0')

    await log.record(numbered(2))

    assert numbers(await log.tail(10)) == [1, 2]
    assert disk.read(log_path).count(b"\n") == 3


async def test_a_last_line_without_its_newline_is_still_read(
    log: JsonlAuditLog, log_path: Path
) -> None:
    disk.write(log_path, as_line(numbered(1)), as_line(numbered(2)).rstrip(b"\n"))

    assert numbers(await log.tail(10)) == [1, 2]


async def test_a_line_written_by_a_newer_build_is_read_without_the_keys_it_added(
    log: JsonlAuditLog, log_path: Path
) -> None:
    disk.write(log_path, as_line(numbered(1)).replace(b"{", b'{"added_in_contract_2": "x", ', 1))

    assert await log.tail(1) == (numbered(1),)


async def test_a_refused_challenge_keeps_its_event_and_reason(log: JsonlAuditLog) -> None:
    refused = AuditRecord(
        at=ELM_EPOCH,
        kind=AuditKind.CHALLENGE,
        event=AuditEvent.REFUSED,
        reason=ReasonCode.CHALLENGE_EXPIRED,
        challenge_id=ChallengeId("challenge-9"),
    )

    await log.record(refused)

    assert await log.tail(1) == (refused,)


# ------------------------------------------------------------------------------------------------
# `tail` reads a file backwards, a block of 64 KiB at a time, and never as a whole.
#
# So a line may begin in one block and end in another, a line break may sit on either side of a
# block's edge, and a stretch of damage may be far longer than any record. None of that may cost a
# record, and none of it may cost more time or memory than the bytes that are there.
# ------------------------------------------------------------------------------------------------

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

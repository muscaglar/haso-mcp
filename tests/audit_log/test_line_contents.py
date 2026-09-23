"""What a line may hold: the documented audit fields and nothing else, readable by its owner only.

The audit log is where entity ids and what a person said are kept on purpose. A key, a key hash,
a token, state attributes, announcement text and a node's answer to an announcement have no
business there, whoever writes the record and whichever field they put it in.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    ClientId,
    ClientKind,
    EntryPoint,
    OutboxItemId,
)
from haso_house.testing import ELM_EPOCH, FakeClock, RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.disk import complete_record, numbered

DECLARED = frozenset(spec.name for spec in fields(AuditRecord))
"""Every field of a record: the ONLY keys a line may hold, and all of them when all are set."""

API_KEY = "canary-api-key-of-the-kitchen-node"
KEY_HASH = "canary-sha256-of-that-key"
HA_TOKEN = "canary-home-assistant-token"
STATE_ATTRIBUTES = "canary-brightness-and-media-title"
ANNOUNCEMENT = "The washing machine has finished."
ANSWER = "yes, start the tumble dryer"
UTTERANCE = "turn on the kitchen lights"
CANARIES = (API_KEY, KEY_HASH, HA_TOKEN, STATE_ATTRIBUTES, ANNOUNCEMENT, ANSWER)

VOICE = ClientKind.VOICE


@dataclass(frozen=True, slots=True)
class Writer:
    """Who a record is about, the entry point it came through, and the free text that came along."""

    client_kind: ClientKind
    tool: EntryPoint
    text: str


WRITERS = [
    pytest.param(Writer(VOICE, EntryPoint.ACT, UTTERANCE), id="a-person-speaking"),
    pytest.param(Writer(VOICE, EntryPoint.RESOURCE_OUTBOX, ANNOUNCEMENT), id="a-node-reading"),
    pytest.param(Writer(VOICE, EntryPoint.OUTBOX_ACK, ANSWER), id="a-node-answering"),
]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class CarelessRecord(AuditRecord):
    """What a careless change could turn an audit record into: fields that must never be kept."""

    key: str | None = None
    key_hash: str | None = None
    token: str | None = None
    attributes: str | None = None
    announcement: str | None = None


def _careless(kind: AuditKind, writer: Writer) -> CarelessRecord:
    """A record with EVERY field set, the five forbidden ones included."""
    text = ANNOUNCEMENT if kind is AuditKind.ANNOUNCEMENT else writer.text
    complete = complete_record()
    declared: dict[str, Any] = {name: getattr(complete, name) for name in DECLARED}
    declared |= {"kind": kind, "client_kind": writer.client_kind, "tool": writer.tool}
    declared |= {"text": text, "text_digest": _digest(text)}
    return CarelessRecord(
        **declared,
        key=API_KEY,
        key_hash=KEY_HASH,
        token=HA_TOKEN,
        attributes=STATE_ATTRIBUTES,
        announcement=ANNOUNCEMENT,
    )


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_line_never_holds_a_key_a_hash_a_token_attributes_or_announcement_text(
    log: JsonlAuditLog, log_path: Path, writer: Writer
) -> None:
    # A record of EVERY kind, one line each: a kind that was given a way of its own to the disk
    # must not get round the allow-list, nor keep the text of a tool that never carries speech.
    for kind in AuditKind:
        record = _careless(kind, writer)
        held = list(record.to_wire().values())
        assert all(canary in held for canary in (*CANARIES[:5], record.text)), "it IS there"
        await log.record(record)

    forbidden = (*CANARIES, _digest(ANNOUNCEMENT), _digest(ANSWER))
    written = disk.read(log_path).decode("ascii").splitlines()
    kept = [
        (kind.value, canary)
        for kind, line in zip(AuditKind, written, strict=True)
        for canary in forbidden
        if canary in line
    ]
    assert kept == [], "the kind of record, and what its line still held"
    lines = disk.lines_of(log_path)
    assert [line["kind"] for line in lines] == [kind.value for kind in AuditKind]
    names = {name for line in lines for name in line}
    assert names <= DECLARED
    assert not [name for name in names if "key" in name or "token" in name or "attribute" in name]


def _documented_fields() -> set[str]:
    """The field names of the table in docs/CONTRACTS.md section 9: the contract of a line."""
    contracts = Path(__file__).resolve().parents[2] / "docs" / "CONTRACTS.md"
    section = contracts.read_text(encoding="utf-8").split("\n## 9. The audit record", 1)[1]
    table = section.split("| Field | Type | Present for |", 1)[1].split("\n\n", 1)[0]
    named_in = (row.strip().strip("|").split("|", 1)[0] for row in table.splitlines()[2:])
    return {name for cell in named_in for name in re.findall(r"`([^`]+)`", cell)}


async def test_every_documented_field_of_a_record_reaches_the_line(
    log: JsonlAuditLog, log_path: Path
) -> None:
    # The log has an allow-list of its own. A field it forgets is dropped without a word, and
    # `haso-mcp insights` then reports a quiet week: no durations, no undos, no dry runs.
    record = complete_record()

    await log.record(record)

    [line] = disk.lines_of(log_path)
    assert set(line) == DECLARED
    assert _documented_fields() == DECLARED, "docs/CONTRACTS.md section 9 names what a line holds"
    assert line["text"] == "open the blinds", "what a person said to the house IS kept, by design"


async def test_an_announcement_record_carries_no_text_at_all(
    log: JsonlAuditLog, log_path: Path
) -> None:
    queued = AuditRecord(
        at=ELM_EPOCH,
        kind=AuditKind.ANNOUNCEMENT,
        event=AuditEvent.QUEUED,
        client_id=ClientId("house-automations"),
        target_client_id=ClientId("kitchen-node"),
        item_id=OutboxItemId("item-1"),
        text=ANNOUNCEMENT,
        text_digest="1" * 64,
    )

    await log.record(queued)

    assert disk.lines_of(log_path) == [
        {
            "at": "2026-03-02T08:00:00+00:00",
            "kind": "announcement",
            "event": "queued",
            "client_id": "house-automations",
            "target_client_id": "kitchen-node",
            "item_id": "item-1",
        }
    ]
    [read_back] = await log.tail(1)
    assert read_back.text is None
    assert read_back.text_digest is None, "a digest of a templated sentence can be guessed"


NEVER_AN_UTTERANCE = [
    pytest.param(AuditKind.ANNOUNCEMENT, VOICE, EntryPoint.ACT, id="kind-announcement"),
    pytest.param(AuditKind.AUTH, VOICE, EntryPoint.ACT, id="kind-auth"),
    pytest.param(AuditKind.CONFIG, VOICE, EntryPoint.ACT, id="kind-config"),
    pytest.param(AuditKind.TOOL_CALL, VOICE, EntryPoint.OUTBOX_ACK, id="tool-outbox-ack"),
    pytest.param(AuditKind.TOOL_CALL, None, EntryPoint.RESOURCE_OUTBOX, id="tool-resource-outbox"),
]
"""One reason at a time why free text cannot be what a person said; the rest says it could be."""


@pytest.mark.parametrize(("kind", "client_kind", "tool"), NEVER_AN_UTTERANCE)
async def test_free_text_is_dropped_wherever_it_cannot_be_what_a_person_said(
    log: JsonlAuditLog,
    log_path: Path,
    kind: AuditKind,
    client_kind: ClientKind | None,
    tool: EntryPoint | None,
) -> None:
    careless = AuditRecord(
        at=ELM_EPOCH,
        kind=kind,
        client_kind=client_kind,
        tool=tool,
        text=ANNOUNCEMENT,
        text_digest=_digest(ANNOUNCEMENT),
    )

    await log.record(careless)

    [line] = disk.lines_of(log_path)
    assert "text" not in line
    assert "text_digest" not in line, "a digest of a templated sentence can be guessed"
    written = disk.read(log_path).decode("ascii")
    assert ANNOUNCEMENT not in written
    assert _digest(ANNOUNCEMENT) not in written
    assert line["kind"] == kind.value, "the rest of the record is kept"


@pytest.mark.parametrize(
    ("kind", "client_kind", "tool"),
    [
        (AuditKind.TOOL_CALL, VOICE, EntryPoint.HANDLE_UTTERANCE),
        (AuditKind.DECISION, VOICE, EntryPoint.ACT),
        (AuditKind.TOOL_CALL, None, None),
    ],
)
async def test_what_a_person_said_to_the_house_is_kept_with_its_digest(
    log: JsonlAuditLog, kind: AuditKind, client_kind: ClientKind | None, tool: EntryPoint | None
) -> None:
    said = AuditRecord(
        at=ELM_EPOCH,
        kind=kind,
        client_kind=client_kind,
        tool=tool,
        text=UTTERANCE,
        text_digest=_digest(UTTERANCE),
    )

    await log.record(said)

    assert await log.tail(1) == (said,), "attribution is what the audit log is FOR"


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX notion")
async def test_audit_files_are_readable_by_their_owner_only(log_path: Path, line_size: int) -> None:
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=2 * line_size, clock=FakeClock())

    for number in (1, 2, 3):
        await log.record(numbered(number))

    modes = {name: oct(disk.mode(log_path.with_name(name))) for name in disk.audit_files(log_path)}
    assert modes == {"audit.jsonl": "0o600", "audit.1.jsonl": "0o600"}

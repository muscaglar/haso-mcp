"""What a line may hold: the documented audit fields and nothing else, readable by its owner only.

The audit log is where entity ids and what a person said are kept on purpose. A key, a key hash,
a token, state attributes, announcement text and a node's answer to an announcement have no
business there, whoever writes the record and whichever field they put it in.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from haso_house.audit import JsonlAuditLog
from haso_house.domain.audit import AuditEvent, AuditKind, AuditRecord
from haso_house.domain.clients import ClientKind
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.evidence import EvidenceKind
from haso_house.domain.ids import (
    ChallengeId,
    ClientId,
    DecisionId,
    EntityId,
    OutboxItemId,
    PolicyHash,
    RequestId,
    SessionId,
)
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.testing.fake_clock import ELM_EPOCH
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.audit_log import disk
from tests.audit_log.records import numbered

DOCUMENTED_KEYS = frozenset(
    {
        "at", "kind", "event", "count", "request_id", "client_id", "client_kind", "session_id",
        "tool", "target_client_id", "status", "reason", "decision_id", "outcome", "tier",
        "policy_hash", "entity_ids", "failed_ids", "services", "serial", "challenge_id",
        "evidence_kind", "evidence_entity", "item_id", "tainted", "wake_word", "text",
        "text_digest",
    }
)  # fmt: skip
"""Section 9 of docs/CONTRACTS.md, written out a second time on purpose."""

API_KEY = "canary-api-key-of-the-kitchen-node"
KEY_HASH = "canary-sha256-of-that-key"
HA_TOKEN = "canary-home-assistant-token"
STATE_ATTRIBUTES = "canary-brightness-and-media-title"
ANNOUNCEMENT = "The washing machine has finished."
ANSWER = "yes, start the tumble dryer"
UTTERANCE = "turn on the kitchen lights"
CANARIES = (API_KEY, KEY_HASH, HA_TOKEN, STATE_ATTRIBUTES, ANNOUNCEMENT, ANSWER)

VOICE, OPERATOR, AUTOMATION = ClientKind.VOICE, ClientKind.OPERATOR, ClientKind.AUTOMATION


@dataclass(frozen=True, slots=True)
class Writer:
    """Who a record is about, the entry point it came through, and the free text that came along."""

    client_kind: ClientKind
    tool: EntryPoint
    text: str


WRITERS = [
    pytest.param(Writer(VOICE, EntryPoint.ACT, UTTERANCE), id="a-person-speaking"),
    pytest.param(
        Writer(AUTOMATION, EntryPoint.HOOK_ANNOUNCE, ANNOUNCEMENT), id="the-announce-hook"
    ),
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


def _careless(kind: AuditKind, event: AuditEvent | None, writer: Writer) -> CarelessRecord:
    """A record with EVERY field set, the five forbidden ones included."""
    text = ANNOUNCEMENT if kind is AuditKind.ANNOUNCEMENT else writer.text
    return CarelessRecord(
        at=ELM_EPOCH,
        kind=kind,
        event=event,
        count=2,
        request_id=RequestId("request-41"),
        client_id=ClientId("kitchen-node"),
        target_client_id=ClientId("lounge-node"),
        client_kind=writer.client_kind,
        session_id=SessionId("session-1"),
        tool=writer.tool,
        status=EnvelopeStatus.REFUSED,
        reason=ReasonCode.NEVER_TIER,
        decision_id=DecisionId("decision-17"),
        outcome=DecisionOutcome.REFUSED,
        tier=Tier.NEVER,
        entity_ids=(EntityId("lock.front_door"),),
        failed_ids=(EntityId("cover.garage_door"),),
        services=("light.turn_on",),
        policy_hash=PolicyHash("policy-hash-1"),
        serial=7,
        challenge_id=ChallengeId("challenge-1"),
        evidence_kind=EvidenceKind.ENTITY_EDGE,
        evidence_entity=EntityId("binary_sensor.kitchen_confirm_button"),
        item_id=OutboxItemId("item-1"),
        tainted=True,
        wake_word=False,
        text=text,
        text_digest=_digest(text),
        key=API_KEY,
        key_hash=KEY_HASH,
        token=HA_TOKEN,
        attributes=STATE_ATTRIBUTES,
        announcement=ANNOUNCEMENT,
    )


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("event", [None, *AuditEvent])
@pytest.mark.parametrize("kind", list(AuditKind))
async def test_a_line_never_holds_a_key_a_hash_a_token_attributes_or_announcement_text(
    log: JsonlAuditLog, log_path: Path, kind: AuditKind, event: AuditEvent | None, writer: Writer
) -> None:
    record = _careless(kind, event, writer)
    in_the_record = list(record.to_wire().values())
    assert all(canary in in_the_record for canary in (*CANARIES[:5], record.text)), "it IS there"

    await log.record(record)

    written = disk.read(log_path).decode("ascii")
    assert not [canary for canary in CANARIES if canary in written]
    assert not [text for text in (ANNOUNCEMENT, ANSWER) if _digest(text) in written]
    [line] = disk.lines_of(log_path)
    assert set(line) <= DOCUMENTED_KEYS
    assert not [name for name in line if "key" in name or "token" in name or "attribute" in name]
    assert (line["kind"], line.get("event")) == (kind.value, event.value if event else None)


async def test_the_documented_fields_of_a_record_all_reach_the_line(
    log: JsonlAuditLog, log_path: Path
) -> None:
    await log.record(_careless(AuditKind.TOOL_CALL, None, Writer(VOICE, EntryPoint.ACT, UTTERANCE)))

    [line] = disk.lines_of(log_path)
    assert set(line) == DOCUMENTED_KEYS - {"event"}
    assert line["text"] == UTTERANCE, "what a person said to the house IS kept, by design"
    assert line["entity_ids"] == ["lock.front_door"]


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
    pytest.param(AuditKind.TOOL_CALL, AUTOMATION, EntryPoint.ACT, id="client-automation"),
    pytest.param(AuditKind.DECISION, AUTOMATION, None, id="client-automation-no-tool"),
    pytest.param(AuditKind.TOOL_CALL, VOICE, EntryPoint.HOOK_ANNOUNCE, id="tool-hook-announce"),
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
        (AuditKind.TOOL_CALL, OPERATOR, EntryPoint.POLICY_EXPLAIN),
        (AuditKind.DECISION, VOICE, EntryPoint.ACT),
        (AuditKind.EXECUTION, VOICE, EntryPoint.RUN_ROUTINE),
        (AuditKind.CHALLENGE, VOICE, EntryPoint.ACT),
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
    log = JsonlAuditLog(log_path, RecordingTelemetry(), max_bytes=2 * line_size)

    for number in (1, 2, 3):
        await log.record(numbered(number))

    modes = {name: oct(disk.mode(log_path.with_name(name))) for name in disk.audit_files(log_path)}
    assert modes == {"audit.jsonl": "0o600", "audit.1.jsonl": "0o600"}

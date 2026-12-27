"""Audit records a test can tell apart, and the files they land in: looking, and tampering."""

from __future__ import annotations

import fcntl
import json
import os
import stat
from collections.abc import Iterable
from dataclasses import fields, replace
from datetime import timedelta
from pathlib import Path
from typing import cast

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    ChallengeId,
    ClientConfirm,
    ClientId,
    ClientKind,
    DecisionId,
    DecisionOutcome,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    EvidenceKind,
    JsonValue,
    Mount,
    OutboxItemId,
    OutboxPriority,
    PolicyHash,
    ReasonCode,
    RequestId,
    RoutineId,
    SceneId,
    SessionId,
    Tier,
)
from haso_house.testing import ELM_EPOCH

# ------------------------------------------------------------------------------------------------
# Looking at audit files, and tampering with them, the way an operator or a full disk would.
#
# Plain blocking calls, kept in one place and out of the async test bodies: a test shares its event
# loop with nothing, so there is nobody to hold up.
# ------------------------------------------------------------------------------------------------


def read(path: Path) -> bytes:
    """The bytes of one file."""
    return path.read_bytes()


def write(path: Path, *pieces: bytes) -> None:
    """Replace a file with `pieces`, one after the other."""
    path.write_bytes(b"".join(pieces))


def size(path: Path) -> int:
    """How many bytes a file holds."""
    return path.stat().st_size


def mode(path: Path) -> int:
    """The permission bits of a file."""
    return stat.S_IMODE(path.stat().st_mode)


def make_directory(path: Path) -> None:
    """Create a directory, for a log to live in or to stand in a log's way."""
    path.mkdir()


def make_empty_file(path: Path) -> None:
    """Create a file with nothing in it."""
    path.touch()


def is_directory(path: Path) -> bool:
    """Whether a directory is (still) there."""
    return path.is_dir()


def exists(path: Path) -> bool:
    """Whether anything is there."""
    return path.exists()


def audit_files(log_path: Path) -> list[str]:
    """The names of the current file and everything beside it that starts the same way, sorted."""
    return sorted(path.name for path in log_path.parent.glob(f"{log_path.stem}*"))


def bytes_on_disk(log_path: Path) -> int:
    """What the current file and its neighbours take up together."""
    return sum(path.stat().st_size for path in log_path.parent.glob(f"{log_path.stem}*"))


def lines_of(path: Path) -> list[dict[str, JsonValue]]:
    """Every line of one audit file as a JSON object. Fails on a line that is not a whole one."""
    raw = path.read_bytes()
    assert raw.endswith(b"\n"), "the file ends in the middle of a line"
    return [cast("dict[str, JsonValue]", json.loads(line)) for line in raw.splitlines()]


def numbers_in(path: Path) -> list[int]:
    """The numbers of the `numbered` records in one audit file, in file order."""
    return numbers(AuditRecord.from_wire(line) for line in lines_of(path))


def lock_file(log_path: Path) -> Path:
    """The file every user of one audit log locks: part of what the log leaves on a disk."""
    return log_path.with_name(f".{log_path.name}.lock")


def is_locked(log_path: Path) -> bool:
    """Whether somebody holds the lock on the audit files right now. Asks without waiting."""
    descriptor = os.open(lock_file(log_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


# ------------------------------------------------------------------------------------------------
# Audit records from the fictional Elm Cottage that a test can tell apart.
# ------------------------------------------------------------------------------------------------


def numbered(number: int, kind: AuditKind = AuditKind.DECISION) -> AuditRecord:
    """A record known by its number. Every number below 10000 takes the same room in a file."""
    return AuditRecord(
        at=ELM_EPOCH + timedelta(seconds=number),
        kind=kind,
        request_id=RequestId(f"request-{number:04d}"),
        client_id=ClientId("kitchen-node"),
    )


def complete_record() -> AuditRecord:
    """A record with EVERY field of `AuditRecord` set: what a field must survive to be of use.

    No real record looks like this. It fails when a field was added and given no value here, so
    that a field `haso-mcp insights` comes to depend on cannot be forgotten on the way to the disk.
    """
    record = AuditRecord(
        at=ELM_EPOCH,
        kind=AuditKind.TOOL_CALL,
        event=AuditEvent.CONSUMED,
        count=2,
        request_id=RequestId("request-41"),
        client_id=ClientId("kitchen-node"),
        target_client_id=ClientId("lounge-node"),
        client_kind=ClientKind.VOICE,
        session_id=SessionId("session-1"),
        tool=EntryPoint.ACT,
        mount=Mount.VOICE,
        status=EnvelopeStatus.PARTIAL,
        reason=ReasonCode.SOME_CALLS_FAILED,
        duration_ms=412,
        decision_id=DecisionId("decision-17"),
        undo_of=DecisionId("decision-16"),
        dry_run=True,
        replayed=True,
        outcome=DecisionOutcome.APPROVED,
        tier=Tier.WITNESS,
        entity_ids=(EntityId("cover.lounge_blind"),),
        entity_count=1,
        failed_ids=(EntityId("cover.study_blind"),),
        services=("cover.open_cover",),
        policy_hash=PolicyHash("policy-hash-1"),
        serial=7,
        challenge_id=ChallengeId("challenge-1"),
        evidence_kind=EvidenceKind.ENTITY_EDGE,
        evidence_entity=EntityId("binary_sensor.kitchen_confirm_button"),
        item_id=OutboxItemId("item-1"),
        scene_id=SceneId("sc-1"),
        confirm=ClientConfirm.ALWAYS,
        routine=RoutineId("goodnight"),
        for_minutes=360,
        priority=OutboxPriority.HIGH,
        tainted=False,
        wake_word=True,
        text="open the blinds",
        text_digest="0" * 64,
    )
    unset = [spec.name for spec in fields(record) if getattr(record, spec.name) in (None, ())]
    assert not unset, f"give `complete_record` a value for {unset}"
    return record


def numbers(records: Iterable[AuditRecord]) -> list[int]:
    """The numbers of records made by `numbered`, in the order given."""
    return [int(str(record.request_id).removeprefix("request-")) for record in records]


def as_line(record: AuditRecord) -> bytes:
    """A record the way any JSON-lines writer would put it in a file."""
    return json.dumps(record.to_wire()).encode() + b"\n"


def filling(number: int, line_bytes: int) -> AuditRecord:
    """A `numbered` record whose `as_line` takes exactly `line_bytes`, made up with things said."""
    empty = replace(numbered(number), text="")
    return replace(empty, text="a" * (line_bytes - len(as_line(empty))))

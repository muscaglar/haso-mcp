"""Audit records: the append-only trail of who asked for what, and what the server did."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from enum import StrEnum
from typing import Any, cast

from haso_house.domain.actions import Tier
from haso_house.domain.calls import EntryPoint, Mount
from haso_house.domain.challenges import EvidenceKind
from haso_house.domain.clients import ClientConfirm, ClientKind
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.envelope import EnvelopeStatus, ReasonCode
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import (
    ChallengeId,
    ClientId,
    DecisionId,
    EntityId,
    JsonValue,
    OutboxItemId,
    PolicyHash,
    RequestId,
    RoutineId,
    SceneId,
    SessionId,
)
from haso_house.domain.outbox import OutboxPriority


class AuditKind(StrEnum):
    """What a record is about. One record per event; `request_id` links the events of a call."""

    TOOL_CALL = "tool_call"
    DECISION = "decision"
    EXECUTION = "execution"
    CHALLENGE = "challenge"
    ANNOUNCEMENT = "announcement"
    AUTH = "auth"
    CONFIG = "config"
    SCENE = "scene"
    """An agent scene was saved, replaced or deleted: what the server keeps, not the house."""


class AuditEvent(StrEnum):
    """The closed set of words that refine an `AuditKind`, grouped below by the kind they refine."""

    # challenge
    MINTED = "minted"
    CONSUMED = "consumed"
    DECLINED = "declined"
    REFUSED = "refused"
    # announcement
    QUEUED = "queued"
    ACKED = "acked"
    # auth
    MISSING_KEY = "missing_key"
    UNKNOWN_KEY = "unknown_key"
    EXPIRED_KEY = "expired_key"
    SUSPENDED = "suspended"
    WRONG_MOUNT = "wrong_mount"
    # config
    CLIENTS_LOADED = "clients_loaded"
    POLICY_LOADED = "policy_loaded"
    # scene
    SAVED = "saved"
    REPLACED = "replaced"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditRecord:
    """One line of the audit log; every field except `at` (UTC) and `kind` is optional.

    It never holds keys, tokens, key hashes or state attributes (docs/CONTRACTS.md section 9).

    Attributes:
        count: How many identical events this record stands for (coalesced floods).
        duration_ms: On a TOOL_CALL: how long the call took, in whole milliseconds.
        tainted: The SERVER's view of the session, not the client's claim; on a queued
            ANNOUNCEMENT, what clients.yaml says of the helper its text came from.
        dry_run: True on the DECISION and the TOOL_CALL of a dry run; no EXECUTION ever follows.
        replayed: True on the TOOL_CALL of a call answered with a result already given.
        undo_of: On the DECISION and EXECUTION of an `undo`: the decision it reverses.
        entity_count: On a DECISION: how many entities were held against the caps (a group is
            its members, each once), which `entity_ids`, the ids as ASKED for, does not say. On
            a SCENE record: how many lights the scene holds.
        scene_id: The agent scene a SCENE record, or the DECISION of a scene's run, is about:
            its id, never its name, which is somebody's words.
        confirm: The `confirm` of the client's entry that has the request asked about first: on a
            DECISION on the key alone, both when it is asked and when a yes let it run, and on
            a CHALLENGE that was minted for it, or consumed by a yes.
        routine: On a DECISION that refused a routine policy.yaml declares and the client's own
            list leaves out (`out_of_scope`): its id. An id nobody declared is never recorded.
        for_minutes: On the DECISION and EXECUTION of a routine asked for with a length of time:
            that length, in minutes.
        text: The utterance, stored only when `audit_text` says so; `text_digest` always is.
    """

    at: datetime
    kind: AuditKind
    event: AuditEvent | None = None
    count: int | None = None
    request_id: RequestId | None = None
    client_id: ClientId | None = None
    target_client_id: ClientId | None = None
    client_kind: ClientKind | None = None
    session_id: SessionId | None = None
    tool: EntryPoint | None = None
    mount: Mount | None = None
    status: EnvelopeStatus | None = None
    reason: ReasonCode | None = None
    duration_ms: int | None = None
    decision_id: DecisionId | None = None
    undo_of: DecisionId | None = None
    dry_run: bool | None = None
    replayed: bool | None = None
    outcome: DecisionOutcome | None = None
    tier: Tier | None = None
    entity_ids: tuple[EntityId, ...] = ()
    entity_count: int | None = None
    failed_ids: tuple[EntityId, ...] = ()
    services: tuple[str, ...] = ()
    policy_hash: PolicyHash | None = None
    serial: int | None = None
    challenge_id: ChallengeId | None = None
    evidence_kind: EvidenceKind | None = None
    evidence_entity: EntityId | None = None
    item_id: OutboxItemId | None = None
    scene_id: SceneId | None = None
    confirm: ClientConfirm | None = None
    routine: RoutineId | None = None
    for_minutes: int | None = None
    priority: OutboxPriority | None = None
    tainted: bool | None = None
    wake_word: bool | None = None
    text: str | None = None
    text_digest: str | None = None

    def to_wire(self) -> dict[str, JsonValue]:
        """The record as one JSON object; unset fields and empty lists are omitted."""
        wire: dict[str, JsonValue] = {}
        for spec in fields(self):
            value: object = getattr(self, spec.name)
            if value is not None and value != ():
                wire[spec.name] = _wire_value(value)
        return wire

    @classmethod
    def from_wire(cls, wire: Mapping[str, JsonValue]) -> AuditRecord:
        """Parse one audit log line, so that an old build reads a new log.

        An unknown key is ignored, and a word this build does not know leaves its field unset:
        who did what, and when, is still told. `kind` and `status` are what a record IS; without
        them it could be counted as something it is not.

        Raises:
            InvalidValueError: `at` or `kind` is missing, a value has the wrong shape, or this
                build knows no such `kind` or `status`.
        """
        try:
            # Each reader has checked and converted its value, which a type checker cannot see.
            known: dict[str, Any] = {
                name: read(wire[name]) for name, read in _READERS.items() if name in wire
            }
            return cls(**known)
        except (KeyError, TypeError, ValueError) as error:
            raise InvalidValueError(f"not an audit record: {error}") from error


def _wire_value(value: object) -> JsonValue:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, tuple):
        return [str(item) for item in cast("tuple[object, ...]", value)]
    if isinstance(value, bool | int):
        return value
    return str(value)


def _text(value: JsonValue) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return value


def _flag(value: JsonValue) -> bool:
    if not isinstance(value, bool):
        raise TypeError("expected true or false")
    return value


def _whole(value: JsonValue) -> int:
    if type(value) is not int:
        raise TypeError("expected an integer")
    return value


def _texts(value: JsonValue) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, list | tuple):
        raise TypeError("expected a list of strings")
    return tuple(_text(item) for item in value)


def _instant(value: JsonValue) -> datetime:
    at = datetime.fromisoformat(_text(value))
    if at.tzinfo is None:  # a reader compares times, and a time with no offset compares with none
        raise ValueError("expected a time with its offset")
    return at


def _member[E: StrEnum](enum: type[E]) -> Callable[[JsonValue], E]:
    return lambda value: enum(_text(value))


def _known_member[E: StrEnum](enum: type[E]) -> Callable[[JsonValue], E | None]:
    """As `_member`, and None for a word a newer build wrote."""
    words = {member.value: member for member in enum}
    return lambda value: words.get(_text(value))


_ENUMS: Mapping[str, type[StrEnum]] = {
    "kind": AuditKind,
    "event": AuditEvent,
    "client_kind": ClientKind,
    "tool": EntryPoint,
    "mount": Mount,
    "status": EnvelopeStatus,
    "reason": ReasonCode,
    "outcome": DecisionOutcome,
    "tier": Tier,
    "evidence_kind": EvidenceKind,
    "priority": OutboxPriority,
    "confirm": ClientConfirm,
}
_WHAT_IT_IS = ("kind", "status")
_LISTS = ("entity_ids", "failed_ids", "services")
_FLAGS = ("tainted", "wake_word", "dry_run", "replayed")
_WHOLES = ("serial", "count", "duration_ms", "entity_count", "for_minutes")


def _reader_for(name: str) -> Callable[[JsonValue], object]:
    if name in _ENUMS:
        return (_member if name in _WHAT_IT_IS else _known_member)(_ENUMS[name])
    if name in _LISTS:
        return _texts
    if name in _FLAGS:
        return _flag
    if name in _WHOLES:
        return _whole
    return _instant if name == "at" else _text


_READERS: Mapping[str, Callable[[JsonValue], object]] = {
    spec.name: _reader_for(spec.name) for spec in fields(AuditRecord)
}
"""How to read each field back from its wire form; identifiers are plain strings on the wire."""


_TEXT_KEPT = frozenset(
    {
        EnvelopeStatus.OK,
        EnvelopeStatus.PARTIAL,
        EnvelopeStatus.REFUSED,
        EnvelopeStatus.NEEDS_CONFIRMATION,
    }
)
"""The calls whose words are kept, whatever the tool: the house handled them, or refused to."""

_A_SENTENCE = frozenset({EntryPoint.HANDLE_UTTERANCE, EntryPoint.RUN_ROUTINE})
"""The tools whose `text` is a whole sentence, which a node offers the house BEFORE its language
model: `run_routine` has a text only when a sentence named the routine."""


def audit_text(text: str, status: EnvelopeStatus, tool: EntryPoint) -> tuple[str | None, str]:
    """Apply the retention rule for what a person said: return `(text to store, digest)`.

    The text is dropped for a `miss`, whose words went on to a language model, and for a SENTENCE
    answered `unavailable`: with the house away that is the answer to any sentence, and it went
    on too. A note or a list item that could not be saved stands nowhere else, so its words stay.
    It never raises: a text no encoding can write must not cost the record of its call.
    """
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    lost = status is EnvelopeStatus.UNAVAILABLE and tool not in _A_SENTENCE
    return (text if lost or status in _TEXT_KEPT else None), digest

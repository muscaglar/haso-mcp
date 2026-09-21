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
from haso_house.domain.clients import ClientKind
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
    SessionId,
)


class AuditKind(StrEnum):
    """What a record is about. One record per event; `request_id` links the events of a call."""

    TOOL_CALL = "tool_call"
    """A tool call ended: the final envelope status and reason."""

    DECISION = "decision"
    """The policy engine decided: tier, outcome, targets and services."""

    EXECUTION = "execution"
    """An approved action ran: which entities changed and which did not."""

    CHALLENGE = "challenge"
    """A confirmation challenge changed state; `event` says how."""

    ANNOUNCEMENT = "announcement"
    """An announcement was queued or acknowledged; `event` says which."""

    AUTH = "auth"
    """A request was turned away before it had a principal."""

    CONFIG = "config"
    """clients.yaml or policy.yaml was (re)loaded; `event` names the file, `serial` its version."""


class AuditEvent(StrEnum):
    """The closed set of words that refine an `AuditKind`. One spelling, for every writer."""

    MINTED = "minted"
    """CHALLENGE: a confirmation challenge was opened."""

    CONSUMED = "consumed"
    """CHALLENGE: it was confirmed and closed."""

    DECLINED = "declined"
    """CHALLENGE: the person said no."""

    REFUSED = "refused"
    """CHALLENGE: a retry was refused; `reason` says why (unknown, expired, mismatch, rounds)."""

    QUEUED = "queued"
    """ANNOUNCEMENT: an automation queued one."""

    ACKED = "acked"
    """ANNOUNCEMENT: the node acknowledged one."""

    MISSING_KEY = "missing_key"
    """AUTH: a request carried no bearer key."""

    UNKNOWN_KEY = "unknown_key"
    """AUTH: no client has the presented key."""

    EXPIRED_KEY = "expired_key"
    """AUTH: the key is past its `not_after`; `client_id` names its owner."""

    SUSPENDED = "suspended"
    """AUTH: the key's client is suspended."""

    WRONG_MOUNT = "wrong_mount"
    """AUTH: a valid key was presented on a mount that does not serve its kind."""

    CLIENTS_LOADED = "clients_loaded"
    """CONFIG: clients.yaml was (re)loaded; `serial` is its version."""

    POLICY_LOADED = "policy_loaded"
    """CONFIG: policy.yaml was loaded; `serial` is its version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditRecord:
    """One line of the audit log. Every field except `at` and `kind` is optional.

    Never recorded: keys, tokens, key hashes, state attributes, or anything a client sent other
    than the fields below. Attribution lives here because Home Assistant sees every action as
    coming from one user.

    Attributes:
        at: When the event happened (UTC).
        kind: What the record is about.
        event: What happened, for the kinds that need more than their name.
        count: How many identical events this one record stands for. Repeated AUTH refusals and
            repeated `rate_limited` calls are coalesced so that a flood cannot fill the log.
        request_id: The inbound request that caused it.
        client_id: The authenticated principal.
        target_client_id: The node an announcement is for (ANNOUNCEMENT).
        client_kind: Its kind.
        session_id: The client's conversation session, from its turn claims.
        tool: The tool that was called.
        mount: The mount a request was refused on (AUTH).
        status: The final envelope status (TOOL_CALL).
        reason: The envelope or refusal reason.
        decision_id: The policy evaluation.
        outcome: The decision (DECISION).
        tier: The tier the request was placed in.
        entity_ids: Targets (DECISION), or entities that changed (EXECUTION).
        failed_ids: Entities that did not change (EXECUTION).
        services: Dotted service names that were approved or called.
        policy_hash: What the decision depended on.
        serial: Policy or clients document serial.
        challenge_id: The challenge concerned.
        evidence_kind: The kind of witness that satisfied it.
        evidence_entity: The entity that was observed.
        item_id: The outbox item concerned.
        tainted: The SERVER's view of the session when the call was served (what the taint
            ledger answered), not the client's claim.
        wake_word: The client's wake-word claim.
        text: The utterance, stored ONLY when the call was handled or refused (see `audit_text`).
        text_digest: SHA-256 of the utterance, always stored when there was one.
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
    decision_id: DecisionId | None = None
    outcome: DecisionOutcome | None = None
    tier: Tier | None = None
    entity_ids: tuple[EntityId, ...] = ()
    failed_ids: tuple[EntityId, ...] = ()
    services: tuple[str, ...] = ()
    policy_hash: PolicyHash | None = None
    serial: int | None = None
    challenge_id: ChallengeId | None = None
    evidence_kind: EvidenceKind | None = None
    evidence_entity: EntityId | None = None
    item_id: OutboxItemId | None = None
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
        """Parse one line of the audit log back into a record. Unknown keys are ignored.

        Ignoring unknown keys lets an older build tail a log that a newer build has written to.

        Raises:
            InvalidValueError: `at` or `kind` is missing, or a value has the wrong shape.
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
    return datetime.fromisoformat(_text(value))


def _member[E: StrEnum](enum: type[E]) -> Callable[[JsonValue], E]:
    return lambda value: enum(_text(value))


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
}
_LISTS = ("entity_ids", "failed_ids", "services")
_FLAGS = ("tainted", "wake_word")


def _reader_for(name: str) -> Callable[[JsonValue], object]:
    if name in _ENUMS:
        return _member(_ENUMS[name])
    if name in _LISTS:
        return _texts
    if name in _FLAGS:
        return _flag
    return {"at": _instant, "serial": _whole, "count": _whole}.get(name, _text)


_READERS: Mapping[str, Callable[[JsonValue], object]] = {
    spec.name: _reader_for(spec.name) for spec in fields(AuditRecord)
}
"""How to read each field back from its wire form; identifiers are plain strings on the wire."""


def audit_text(text: str, status: EnvelopeStatus) -> tuple[str | None, str]:
    """Apply the utterance retention rule: return `(text to store, digest)`.

    What a person said is kept only when the server acted on it or refused it, because those are
    the records someone may have to explain later. For a `miss` (the words meant nothing to the
    house and went on to a language model) only the digest is kept.
    """
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return (None if status is EnvelopeStatus.MISS else text), digest

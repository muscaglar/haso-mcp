"""Reason codes: the stable machine-readable explanation inside a `ToolEnvelope`.

A client branches on these strings, so they are a public contract: a code may be added, never
renamed or reused. Each code belongs to exactly one envelope status (`REASON_STATUS` in
`haso_house.domain.envelope`), and docs/CONTRACTS.md lists which tool can return which code.
"""

from __future__ import annotations

from enum import StrEnum


class ReasonCode(StrEnum):
    """Why a call ended the way it did."""

    # refused: the caller is not allowed to ask for this
    SCOPE_MISSING = "scope_missing"
    CLIENT_SUSPENDED = "client_suspended"
    RATE_LIMITED = "rate_limited"
    TAINTED_SESSION = "tainted_session"
    NEVER_TIER = "never_tier"
    OUT_OF_SCOPE = "out_of_scope"
    TOO_MANY_TARGETS = "too_many_targets"
    # refused: the request itself is unusable
    INVALID_ARGUMENTS = "invalid_arguments"
    UNSUPPORTED_ACTION = "unsupported_action"
    UNKNOWN_ROUTINE = "unknown_routine"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    CONTRACT_UNSUPPORTED = "contract_unsupported"
    OUTBOX_ITEM_UNKNOWN = "outbox_item_unknown"
    OUTBOX_FULL = "outbox_full"
    UNKNOWN_CLIENT = "unknown_client"
    # refused: a confirmation did not complete
    CHALLENGE_UNKNOWN = "challenge_unknown"
    CHALLENGE_EXPIRED = "challenge_expired"
    CHALLENGE_MISMATCH = "challenge_mismatch"
    CHALLENGE_ROUNDS_EXCEEDED = "challenge_rounds_exceeded"
    CHALLENGE_MINT_LIMITED = "challenge_mint_limited"
    CONFIRMATION_DECLINED = "confirmation_declined"
    CONFIRMATION_UNSUPPORTED = "confirmation_unsupported"
    POLICY_CHANGED = "policy_changed"
    WITNESS_UNAVAILABLE = "witness_unavailable"
    # needs_confirmation
    SOFT_CONFIRMATION_REQUIRED = "soft_confirmation_required"
    WITNESS_REQUIRED = "witness_required"
    # unavailable: nothing was wrong with the request; the house could not serve it
    HOUSE_UNAVAILABLE = "house_unavailable"
    HOUSE_NOT_SYNCED = "house_not_synced"
    EXECUTION_FAILED = "execution_failed"
    HISTORY_UNAVAILABLE = "history_unavailable"
    AUDIT_UNAVAILABLE = "audit_unavailable"
    # partial
    SOME_CALLS_FAILED = "some_calls_failed"
    # miss: understood, but nothing in the house matched
    NO_MATCH = "no_match"
    NOT_RECOGNISED = "not_recognised"
    NOT_ACTIONABLE = "not_actionable"

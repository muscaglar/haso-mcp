"""Bounded vocabularies used only by telemetry: every value a metric label or span tag may take.

A metric label is always a member of an enum (from here or from the domain), a bool, or a client
id. That is how cardinality stays bounded: an entity id or a sentence has no type that fits.
"""

from __future__ import annotations

from enum import StrEnum


class ContextKey(StrEnum):
    """The identifiers bound once per unit of work and inherited by every log line and span."""

    REQUEST_ID = "request_id"
    CLIENT_ID = "client_id"
    CLIENT_KIND = "client_kind"
    TOOL = "tool"
    DECISION_ID = "decision_id"
    CHALLENGE_ID = "challenge_id"
    HA_CONNECTION_ID = "ha_connection_id"


class StatusClass(StrEnum):
    """An HTTP status code, reduced to its class."""

    SUCCESS = "2xx"
    REDIRECT = "3xx"
    CLIENT_ERROR = "4xx"
    SERVER_ERROR = "5xx"


class GateRule(StrEnum):
    """Which rule of the pre-authentication gate turned a request away."""

    BODY_TOO_LARGE = "body_too_large"
    PROXY_HEADER = "proxy_header"
    HOST_MISMATCH = "host_mismatch"
    BACKOFF = "backoff"


class AuthFailure(StrEnum):
    """Why a request was turned away with 401 or 403. Decided in ONE place, the gate."""

    MISSING = "missing"
    """No bearer key at all (401)."""

    UNKNOWN_KEY = "unknown_key"
    """No client has that key (401)."""

    EXPIRED_KEY = "expired_key"
    """The key is past its `not_after` (401); its owner is known and recorded."""

    SUSPENDED = "suspended"
    """A valid key of a suspended client (403)."""

    WRONG_MOUNT = "wrong_mount"
    """A valid key on a mount, or the hook, that does not serve its kind or scope (403)."""


class StateRejection(StrEnum):
    """Why an echoed confirmation state was rejected before any use case ran."""

    SEAL = "seal"
    """The seal did not verify: forged, expired, another client's, another tool or arguments."""

    PARSE = "parse"
    """It unsealed, but it is not a state this server wrote."""


class ConfigSource(StrEnum):
    """Which configuration source failed validation."""

    SETTINGS_FILE = "settings_file"
    ENVIRONMENT = "environment"
    CREDENTIAL_FILE = "credential_file"
    POLICY_FILE = "policy_file"
    CLIENTS_FILE = "clients_file"


class ReadSource(StrEnum):
    """Where a voice read was answered from."""

    MIRROR = "mirror"
    HISTORY = "history"
    STATISTICS = "statistics"


class UnsyncCause(StrEnum):
    """Why the registry mirror stopped serving snapshots."""

    LINK_DOWN = "link_down"
    REGISTRY_CHANGED = "registry_changed"
    SYNC_FAILED = "sync_failed"


class StoreOperation(StrEnum):
    """Which operation of the durable outbox store failed."""

    LOAD = "load"
    PUT = "put"
    DISCARD = "discard"


class RequestResult(StrEnum):
    """How one request to Home Assistant ended."""

    OK = "ok"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    UNAVAILABLE = "unavailable"


class SyncResult(StrEnum):
    """How one reload of the registry mirror ended."""

    OK = "ok"
    FAILED = "failed"


class PolicyLayer(StrEnum):
    """Which of the two independent NEVER checks fired."""

    ENGINE = "engine"
    """The policy engine: the expected place, a refused request."""

    FACADE = "facade"
    """The lowest actuation layer: the engine let something through. Always a bug; alert on it."""


class ChallengeEvent(StrEnum):
    """What happened to a confirmation challenge."""

    MINTED = "minted"
    CONSUMED = "consumed"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"
    DECLINED = "declined"
    REFUSED = "refused"


class WaitOutcome(StrEnum):
    """How one long-poll for witness evidence ended."""

    EVIDENCE = "evidence"
    TIMEOUT = "timeout"
    GONE = "gone"


class EvidenceVerdict(StrEnum):
    """What became of a state change on a pinned witness entity."""

    ACCEPTED = "accepted"
    NOT_AN_EDGE = "not_an_edge"
    NOT_LOCAL = "not_local"
    NOT_SETTLED = "not_settled"
    UNCONFIRMED = "unconfirmed"
    NO_PENDING_CHALLENGE = "no_pending_challenge"
    OUTSIDE_WINDOW = "outside_window"


class FastPathOutcome(StrEnum):
    """What the fast path made of a sentence."""

    PLANNED = "planned"
    NOT_RECOGNISED = "not_recognised"
    NOT_ACTIONABLE = "not_actionable"
    NO_MATCH = "no_match"


class OutboxEvent(StrEnum):
    """What happened to an announcement."""

    QUEUED = "queued"
    DELIVERED = "delivered"
    ACKED = "acked"
    EXPIRED = "expired"


class Exporter(StrEnum):
    """Which telemetry pipeline failed to export. Export failures never break the work."""

    LOGS = "logs"
    TRACES = "traces"
    METRICS = "metrics"

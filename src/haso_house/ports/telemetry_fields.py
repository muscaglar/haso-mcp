"""Telemetry vocabulary: the bounded label enums and the value type of every field name."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain import (
    AckResult,
    AuditKind,
    CallStatus,
    ConfirmationKind,
    DecisionOutcome,
    EnvelopeStatus,
    EvidenceKind,
    HaRequestKind,
    HasoError,
    HouseService,
    LinkDownReason,
    Mount,
    OutboxPriority,
    QueryKind,
    RateBucket,
    ReasonCode,
    RecognitionSource,
    ResolutionStatus,
    TaintCause,
    Tier,
)

# ------------------------------------------------------------------------------------------------
# Bounded vocabularies used only by telemetry: every value a metric label or span tag may take.
# ------------------------------------------------------------------------------------------------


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
    NOT_HTTP = "not_http"
    """A connection that is not HTTP (a WebSocket) was closed before the app saw it."""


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
    SUPERSEDED = "superseded"
    """The house or the connection changed during the load; what came back was dropped."""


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


# ------------------------------------------------------------------------------------------------
# The value type of every log field and span attribute. Mirrors docs/TELEMETRY.md section 3.
#
# Declaring the NAMES of fields is not enough: a field called `service` could still be handed an
# entity id, and one called `reason` a sentence. So every name also declares what it may hold: a
# closed enum, a number, a flag, or a SHORT token (an exception class name, a rule id). The
# recording test double enforces it, which is how redaction rule 2 of docs/TELEMETRY.md is checked
# across every package instead of being a matter of care.
# ------------------------------------------------------------------------------------------------

MAX_TOKEN_LENGTH = 64


class TelemetryContractError(HasoError):
    """Code emitted something the catalogue does not declare. Raised by the recording fake only."""


class Token:
    """Marker: a string of at most 64 characters with no white space.

    Long enough for an exception class name, a rule id or a version; too short, and too strict,
    for a sentence. It cannot tell a rule id from an entity id, which is why entity ids have no
    field at all.
    """


class TokenList:
    """Marker: a sequence of `Token`s (mount names, dotted service names)."""


class Whole:
    """Marker: an `int` that is not a `bool`."""


class Number:
    """Marker: an `int` or a `float`, but not a `bool`."""


class Flag:
    """Marker: a `bool`."""


type FieldType = (
    type[Enum] | type[Token] | type[TokenList] | type[Whole] | type[Number] | type[Flag]
)

_WHOLE_FIELDS = (
    "areas", "attempt", "candidates", "clamps", "clients", "clients_serial", "contract",
    "contract_max", "contract_min", "entities", "entity_count", "executed", "failed", "generation",
    "items", "kept", "lines", "matched", "never_rules", "policy_serial", "redacted", "rounds",
    "routines", "rows", "serial",
)  # fmt: skip
_NUMBER_FIELDS = (
    "days_left", "duration_ms", "retry_in_s", "seconds", "timeout_s", "ttl_s", "waited_ms",
)  # fmt: skip
_FLAG_FIELDS = ("compatible", "confirmed", "replayed", "tainted", "tidied")
_TOKEN_FIELDS = (
    "clamp_id", "error_code", "error_type", "ha_version", "intent", "key_owner", "mode",
    "node_name", "node_version", "rule_id", "version",
)  # fmt: skip
_ENUM_FIELDS: Mapping[str, tuple[type[Enum], ...]] = {
    "bucket": (RateBucket,),
    "cause": (LinkDownReason, TaintCause, UnsyncCause, StateRejection),
    "evidence_kind": (EvidenceKind,),
    "exporter": (Exporter,),
    "failure": (AuthFailure,),
    "kind": (ConfirmationKind, AuditKind, QueryKind),
    "mount": (Mount,),
    "operation": (StoreOperation,),
    "outcome": (DecisionOutcome, FastPathOutcome, WaitOutcome),
    "priority": (OutboxPriority,),
    "reason": (ReasonCode,),
    "request": (HaRequestKind,),
    "result": (AckResult, RequestResult, SyncResult),
    "rule": (GateRule,),
    "service": (HouseService,),
    "source": (ConfigSource, RecognitionSource, ReadSource),
    "status": (EnvelopeStatus, CallStatus, ResolutionStatus),
    "status_class": (StatusClass,),
    "tier": (Tier,),
    "verdict": (EvidenceVerdict,),
}

FIELD_TYPES: Mapping[str, tuple[FieldType, ...]] = MappingProxyType(
    {
        **dict.fromkeys(_WHOLE_FIELDS, (Whole,)),
        **dict.fromkeys(_NUMBER_FIELDS, (Number,)),
        **dict.fromkeys(_FLAG_FIELDS, (Flag,)),
        **dict.fromkeys(_TOKEN_FIELDS, (Token,)),
        **dict.fromkeys(("mounts", "services"), (TokenList,)),
        **_ENUM_FIELDS,
    }
)
"""What each field or attribute NAME may hold, wherever it appears. None is always allowed.

One name has one meaning across the catalogue, so a few names list several enums (`status` is an
envelope status on `tool.call.finished` and a call status on `executor.call`). Complete: a test
asserts that every name used by an event or a span is declared here.
"""


def fits(value: object, kind: FieldType) -> bool:
    """Whether `value` is an acceptable value of `kind`."""
    marker = _MARKERS.get(kind)
    return marker(value) if marker is not None else isinstance(value, kind)


def check_values(what: str, values: Mapping[str, object]) -> None:
    """Raise `TelemetryContractError` when a value does not fit the type its name declares.

    Names the catalogue does not know are the caller's business (`check_event` reports them).
    """
    for name, value in values.items():
        kinds = FIELD_TYPES.get(name, ())
        if value is not None and kinds and not any(fits(value, kind) for kind in kinds):
            allowed = " | ".join(kind.__name__ for kind in kinds)
            raise TelemetryContractError(f"{what}: {name} must be {allowed}")


def _is_token(value: object) -> bool:
    if not isinstance(value, str) or isinstance(value, Enum):
        return False
    return 0 < len(value) <= MAX_TOKEN_LENGTH and not any(char.isspace() for char in value)


def _is_token_list(value: object) -> bool:
    if isinstance(value, str) or not isinstance(value, Sequence):
        return False
    return all(_is_token(item) for item in cast("Sequence[object]", value))


def _is_whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_flag(value: object) -> bool:
    return isinstance(value, bool)


_MARKERS: Mapping[FieldType, Callable[[object], bool]] = {
    Token: _is_token,
    TokenList: _is_token_list,
    Whole: _is_whole,
    Number: _is_number,
    Flag: _is_flag,
}

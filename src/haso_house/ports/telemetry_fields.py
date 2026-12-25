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
    NoteSource,
    OutboxPriority,
    QueryKind,
    RateBucket,
    ReasonCode,
    RecognitionSource,
    ResolutionStatus,
    TaintCause,
    Tier,
)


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
    METHOD = "method"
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
    """A valid key on a mount that does not serve its kind or scope (403)."""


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
    HOUSEHOLD_FILE = "household_file"


class MailVerdict(StrEnum):
    """What the mail ingest decided about one message; all but ACCEPTED are rejections."""

    ACCEPTED = "accepted"
    TOO_LARGE = "too_large"
    SENDER_NOT_LISTED = "sender_not_listed"
    NOT_AUTHENTICATED = "not_authenticated"
    """No trusted `Authentication-Results` header said `dmarc=pass` for the sender's domain."""

    UNREADABLE = "unreadable"
    """The message could not be parsed, or holds no text at all."""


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
    """Which operation of a durable store failed: the outbox's, the scenes file's or the keys'."""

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
    PRESS_AGAIN = "press_again"
    TIMEOUT = "timeout"
    GONE = "gone"


class EvidenceVerdict(StrEnum):
    """What became of a state change on a pinned witness entity."""

    ACCEPTED = "accepted"
    NOT_AN_EDGE = "not_an_edge"
    NOT_LOCAL = "not_local"
    UNCONFIRMED = "unconfirmed"
    DEBOUNCED = "debounced"
    NO_PENDING_CHALLENGE = "no_pending_challenge"
    OUTSIDE_WINDOW = "outside_window"


class FastPathOutcome(StrEnum):
    """What the fast path made of a sentence."""

    PLANNED = "planned"
    ROUTINE = "routine"
    """The WHOLE sentence named a routine of policy.yaml: the call became its `run_routine`."""

    SCENE = "scene"
    """The WHOLE sentence named an agent scene the caller may see: it is planned as that run."""

    NOT_RECOGNISED = "not_recognised"
    NOT_ACTIONABLE = "not_actionable"
    NO_MATCH = "no_match"


class FastPathRetry(StrEnum):
    """Whether the fast path asked Home Assistant again with the sentence's words made singular."""

    NOT_ASKED = "not_asked"
    """Recognised at once, or not English, too long, with no plural, a name said exactly, or a
    routine named (Home Assistant was not asked at all)."""

    MISSED = "missed"
    """Asked again, and not recognised either, or what it planned may not stand: the first miss."""

    USED = "used"
    """Asked again, and the plan (or the miss) comes from what Home Assistant recognised then."""


class UndoOutcome(StrEnum):
    """What the undo memory made of a run that just ended, or of a call that was abandoned."""

    REMEMBERED = "remembered"
    UNCHANGED = "unchanged"
    """Every target was as asked already, so there is nothing to put back."""

    NOT_UNDOABLE = "not_undoable"
    """No row in the undo table for that kind, a state that did not tell, or a scene was saved."""

    MIXED_STATES = "mixed_states"
    """The targets were in different states before: no SINGLE inverse action puts them back."""

    UNDONE = "undone"
    """The run was an `undo`: the action it reversed cannot be undone again."""

    FORGOTTEN = "forgotten"
    """The caller hung up while its run goes on: there is nothing to undo until that run ends."""


class MutingOutcome(StrEnum):
    """What the memory of volumes made of players that cannot mute, sent a volume by one run."""

    KEPT = "kept"
    """A `mute` kept the volume each had just before: what an `unmute` sets back."""

    ALREADY_MUTED = "already_muted"
    """A `mute` found them at 0 already: the volume kept before stays."""

    NO_VOLUME = "no_volume"
    """A `mute` found no volume in the mirror: none is kept, and what was kept is forgotten."""

    FORGOTTEN = "forgotten"
    """Another volume this server sent them (an `unmute`, a `set_volume`) forgot what was kept."""

    DROPPED = "dropped"
    """The memory was full, so the players muted longest ago were dropped."""


class OutboxEvent(StrEnum):
    """What happened to an announcement."""

    QUEUED = "queued"
    DELIVERED = "delivered"
    ACKED = "acked"
    EXPIRED = "expired"


class AnnounceOutcome(StrEnum):
    """What became of one change of a text helper that a client lists under `announce_from`.

    The first five are decided once per change, the last four once per listing client.
    """

    EMPTY = "empty"
    """Cleared, or not answering: there is nothing to say."""

    BASELINE = "baseline"
    """The first value of a helper that has just appeared; only a later change is spoken."""

    DUPLICATE = "duplicate"
    """The text is what it was: clear the helper to have the same sentence said again."""

    HOUSE_NOT_SYNCED = "house_not_synced"
    """The house was being loaded, and that load takes this value as the helper's baseline."""

    BACKLOG_FULL = "backlog_full"
    RATE_LIMITED = "rate_limited"
    OUTBOX_FULL = "outbox_full"
    STORE_FAILED = "store_failed"
    QUEUED = "queued"


class Exporter(StrEnum):
    """Which telemetry pipeline failed to export. Export failures never break the work."""

    LOGS = "logs"
    TRACES = "traces"
    METRICS = "metrics"


class ErrorEvent(StrEnum):
    """The error-level log events, as the label of `haso_error_events_total`.

    `LogEvent` cannot be the label type (its module imports the metric catalogue), so the names
    are repeated here; a test keeps them equal to the catalogue's error-level events.
    """

    CONFIG_INVALID = "config.invalid"
    SERVER_SERVICE_CRASHED = "server.service.crashed"
    TOOL_CALL_CRASHED = "tool.call.crashed"
    HA_LINK_AUTH_REJECTED = "ha.link.auth_rejected"
    HA_VOICE_BLOCKED = "ha.voice.blocked"
    HOUSE_SYNC_FAILED = "house.sync.failed"
    EXECUTOR_FORGED_APPROVAL = "executor.forged_approval"
    WITNESS_SOURCE_FAILED = "witness.source.failed"
    OUTBOX_STORE_FAILED = "outbox.store.failed"
    AUDIT_WRITE_FAILED = "audit.write.failed"
    AUDIT_WORDS_FAILED = "audit.words.failed"
    KEYS_LOAD_FAILED = "keys.load.failed"
    KEYS_KEPT_OUT = "keys.kept_out"
    KEYS_KEPT_SUSPENDED = "keys.kept_suspended"
    KEYS_MEMORY_FAILED = "keys.memory.failed"
    SCENES_STORE_FAILED = "scenes.store.failed"


# Every field NAME also declares what it may hold, so that `service` can never be handed an entity
# id nor `reason` a sentence. Mirrors docs/TELEMETRY.md section 3; the recording double enforces it.

MAX_TOKEN_LENGTH = 64
_OUR_PACKAGES = ("haso_house", "haso_mcp")


def crash_site(error: BaseException) -> str | None:
    """Where `error` rose, as `module:function:line`: a code location, never its message or a local.

    The innermost frame of this project's own code when there is one, else the innermost frame;
    None for an error that was never raised.
    """
    ours = last = None
    tb = error.__traceback__
    while tb is not None:
        module = str(tb.tb_frame.f_globals.get("__name__", "?"))
        last = f"{module}:{tb.tb_frame.f_code.co_name}:{tb.tb_lineno}"
        if module.partition(".")[0] in _OUR_PACKAGES:
            ours = last
        tb = tb.tb_next
    site = ours or last
    return None if site is None else site[:MAX_TOKEN_LENGTH]


class TelemetryContractError(HasoError):
    """Code emitted something the catalogue does not declare. Raised by the recording fake only."""


class Token:
    """Marker: a string of at most 64 characters with no white space (a class name, a rule id)."""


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
    "all_area_clients", "areas", "attempt", "candidates", "clamps", "clients", "clients_serial",
    "consecutive", "contract", "contract_max", "contract_min", "entities", "entity_count",
    "executed", "failed", "generation", "http_status", "items", "kept", "length", "lines",
    "matched", "never_rules", "policy_serial", "redacted", "rounds", "routines", "rows", "serial",
    "unreadable", "unresolved",
)  # fmt: skip
_NUMBER_FIELDS = (
    "age_s", "days_left", "duration_ms", "retry_in_s", "seconds", "timeout_s", "ttl_s",
    "waited_ms",
)  # fmt: skip
_FLAG_FIELDS = (
    "compatible", "confirmed", "dry_run", "is_admin", "is_owner", "replaced", "replayed", "tainted",
    "tidied", "transcripts", "truncated",
)  # fmt: skip
_TOKEN_FIELDS = (
    "clamp_id", "error_code", "error_type", "ha_version", "intent", "key_owner", "mode",
    "node_name", "node_version", "rule_id", "task", "version", "where",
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
    "outcome": (DecisionOutcome, FastPathOutcome, WaitOutcome, UndoOutcome, MutingOutcome),
    "priority": (OutboxPriority,),
    "reason": (ReasonCode, MailVerdict, AnnounceOutcome),
    "request": (HaRequestKind,),
    "result": (AckResult, RequestResult, SyncResult),
    "retry": (FastPathRetry,),
    "rule": (GateRule,),
    "service": (HouseService,),
    "source": (ConfigSource, RecognitionSource, ReadSource, NoteSource),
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

A name that several events share lists several enums. Complete: a test asserts that every name
used by an event or a span is declared here.
"""


def fits(value: object, kind: FieldType) -> bool:
    """Whether `value` is an acceptable value of `kind`."""
    marker = _MARKERS.get(kind)
    return marker(value) if marker is not None else isinstance(value, kind)


def check_values(what: str, values: Mapping[str, object]) -> None:
    """Raise `TelemetryContractError` when a value does not fit the type its name declares.

    Names the catalogue does not know pass: `check_event` reports those.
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

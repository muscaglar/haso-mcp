"""The Telemetry port and the catalogue of log events and spans it accepts.

The catalogue mirrors docs/TELEMETRY.md; a meta-test keeps the two equal.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import Protocol

from haso_house.ports.telemetry_fields import ContextKey, TelemetryContractError, check_values
from haso_house.ports.telemetry_metrics import LabelValue, MetricName


class LogLevel(StrEnum):
    """The four levels, used as docs/ENGINEERING.md section 6 defines them."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class LogEventSpec:
    """The fixed level of an event and the only field names it may carry."""

    level: LogLevel
    fields: frozenset[str]


class LogEvent(StrEnum):
    """Every log event of v0.1. The value is the event name as it appears in the log."""

    SERVER_STARTED = "server.started"
    SERVER_STOPPING = "server.stopping"
    SERVER_SERVICE_CRASHED = "server.service.crashed"
    CONFIG_LOADED = "config.loaded"
    CONFIG_INVALID = "config.invalid"
    HTTP_GATE_REFUSED = "http.gate.refused"
    HTTP_REQUEST_REJECTED = "http.request.rejected"
    AUTH_FAILED = "auth.failed"
    AUTH_BACKOFF = "auth.backoff"
    TOOL_CALL_FINISHED = "tool.call.finished"
    TOOL_CALL_CRASHED = "tool.call.crashed"
    TOOL_CALL_ABANDONED = "tool.call.abandoned"
    TOOL_CALL_DENIED = "tool.call.denied"
    CONFIRMATION_REQUESTED = "confirmation.requested"
    CONFIRMATION_STATE_REJECTED = "confirmation.state.rejected"
    HA_LINK_CONNECTING = "ha.link.connecting"
    HA_LINK_UP = "ha.link.up"
    HA_LINK_DOWN = "ha.link.down"
    HA_LINK_CLOSED = "ha.link.closed"
    HA_LINK_AUTH_REJECTED = "ha.link.auth_rejected"
    HA_LINK_CLEARTEXT = "ha.link.cleartext"
    HA_CREDENTIAL_ADMIN = "ha.credential.admin"
    HA_CREDENTIAL_SUPERVISOR = "ha.credential.supervisor"
    HA_REQUEST_FAILED = "ha.request.failed"
    HA_REQUEST_TIMED_OUT = "ha.request.timed_out"
    HA_EVENT_DROPPED = "ha.event.dropped"
    HA_VOICE_BLOCKED = "ha.voice.blocked"
    HOUSE_SYNC_FINISHED = "house.sync.finished"
    HOUSE_SYNC_FAILED = "house.sync.failed"
    HOUSE_SYNC_STARVED = "house.sync.starved"
    HOUSE_UNSYNCED = "house.unsynced"
    RESOLVER_RESOLVED = "resolver.resolved"
    POLICY_LOADED = "policy.loaded"
    POLICY_DECISION = "policy.decision"
    POLICY_NEVER_BLOCKED = "policy.never.blocked"
    POLICY_CLAMPED = "policy.clamped"
    EXECUTOR_FINISHED = "executor.finished"
    EXECUTOR_CALL_FAILED = "executor.call.failed"
    EXECUTOR_IDEMPOTENCY_CONFLICT = "executor.idempotency.conflict"
    EXECUTOR_FORGED_APPROVAL = "executor.forged_approval"
    FAST_PATH_PLANNED = "fast_path.planned"
    UNDO_REMEMBERED = "undo.remembered"
    MUTING_REMEMBERED = "muting.remembered"
    CHALLENGE_MINTED = "challenge.minted"
    CHALLENGE_SUPERSEDED = "challenge.superseded"
    CHALLENGE_REFUSED = "challenge.refused"
    CHALLENGE_CONSUMED = "challenge.consumed"
    CHALLENGE_EXPIRED = "challenge.expired"
    CHALLENGE_DECLINED = "challenge.declined"
    WITNESS_EVIDENCE_ACCEPTED = "witness.evidence.accepted"
    WITNESS_EVIDENCE_REJECTED = "witness.evidence.rejected"
    WITNESS_SOURCE_FAILED = "witness.source.failed"
    TAINT_RAISED = "taint.raised"
    TAINT_CLAIM_CONTRADICTED = "taint.claim.contradicted"
    RATELIMIT_LIMITED = "ratelimit.limited"
    ANNOUNCE_PULLED = "announce.pulled"
    ANNOUNCE_DROPPED = "announce.dropped"
    OUTBOX_QUEUED = "outbox.queued"
    OUTBOX_DELIVERED = "outbox.delivered"
    OUTBOX_ACKED = "outbox.acked"
    OUTBOX_EXPIRED = "outbox.expired"
    OUTBOX_STORE_FAILED = "outbox.store.failed"
    OUTBOX_STORE_REPAIRED = "outbox.store.repaired"
    AUDIT_WRITE_FAILED = "audit.write.failed"
    AUDIT_HISTORY_DROPPED = "audit.history.dropped"
    AUDIT_WORDS_FORGOTTEN = "audit.words.forgotten"
    AUDIT_WORDS_FAILED = "audit.words.failed"
    KEYS_LOADED = "keys.loaded"
    KEYS_LOAD_FAILED = "keys.load.failed"
    KEYS_EXPIRING = "keys.expiring"
    KEYS_TAKEN_OUT = "keys.taken_out"
    KEYS_KEPT_OUT = "keys.kept_out"
    KEYS_KEPT_SUSPENDED = "keys.kept_suspended"
    KEYS_MEMORY_FAILED = "keys.memory.failed"
    NODE_HELLO = "node.hello"
    READS_ANSWERED = "reads.answered"
    OPERATOR_READ = "operator.read"
    HOUSEHOLD_AGENDA_READ = "household.agenda.read"
    HOUSEHOLD_NOTES_SEARCHED = "household.notes.searched"
    HOUSEHOLD_NOTES_READ = "household.notes.read"
    HOUSEHOLD_NOTES_APPENDED = "household.notes.appended"
    HOUSEHOLD_NOTES_SHARED_DIRECTORY = "household.notes.shared_directory"
    HOUSEHOLD_TODO_READ = "household.todo.read"
    HOUSEHOLD_TODO_ADDED = "household.todo.added"
    HOUSEHOLD_TODO_COMPLETED = "household.todo.completed"
    HOUSEHOLD_PHONE_SENT = "household.phone.sent"
    HOUSEHOLD_MAIL_INGESTED = "household.mail.ingested"
    HOUSEHOLD_MAIL_REJECTED = "household.mail.rejected"
    HOUSEHOLD_MAIL_POLL_FAILED = "household.mail.poll_failed"
    SCENES_LOADED = "scenes.loaded"
    SCENES_SAVED = "scenes.saved"
    SCENES_STORE_FAILED = "scenes.store.failed"
    TELEMETRY_EXPORT_FAILED = "telemetry.export.failed"
    HOUSEHOLD_SPEECH_STARTED = "household.speech.started"


_E = LogEvent


def _spec(level: LogLevel, *fields: str) -> LogEventSpec:
    return LogEventSpec(level, frozenset(fields))


def _debug(*fields: str) -> LogEventSpec:
    return _spec(LogLevel.DEBUG, *fields)


def _info(*fields: str) -> LogEventSpec:
    return _spec(LogLevel.INFO, *fields)


def _warning(*fields: str) -> LogEventSpec:
    return _spec(LogLevel.WARNING, *fields)


def _error(*fields: str) -> LogEventSpec:
    return _spec(LogLevel.ERROR, *fields)


LOG_EVENTS: Mapping[LogEvent, LogEventSpec] = MappingProxyType(
    {
        _E.SERVER_STARTED: _info("mode", "version", "contract", "mounts"),
        _E.SERVER_STOPPING: _info(),
        _E.SERVER_SERVICE_CRASHED: _error("task", "error_type", "where"),
        _E.CONFIG_LOADED: _info("mode", "policy_serial", "clients_serial"),
        _E.CONFIG_INVALID: _error("source", "error_type"),
        _E.HTTP_GATE_REFUSED: _warning("mount", "rule"),
        _E.HTTP_REQUEST_REJECTED: _warning("mount", "http_status"),
        _E.AUTH_FAILED: _warning("mount", "failure"),
        _E.AUTH_BACKOFF: _warning("mount", "seconds"),
        _E.TOOL_CALL_FINISHED: _info(
            "status", "reason", "duration_ms", "contract", "dry_run", "replayed"
        ),
        _E.TOOL_CALL_CRASHED: _error("error_type", "where"),
        _E.TOOL_CALL_ABANDONED: _info(),
        _E.TOOL_CALL_DENIED: _warning("mount"),
        _E.CONFIRMATION_REQUESTED: _info("kind"),
        _E.CONFIRMATION_STATE_REJECTED: _warning("cause"),
        _E.HA_LINK_CONNECTING: _debug("mode", "attempt"),
        _E.HA_LINK_UP: _info("attempt", "ha_version"),
        _E.HA_LINK_DOWN: _warning("cause", "retry_in_s"),
        _E.HA_LINK_CLOSED: _info(),
        _E.HA_LINK_AUTH_REJECTED: _error("mode"),
        _E.HA_LINK_CLEARTEXT: _warning(),
        _E.HA_CREDENTIAL_ADMIN: _warning("is_admin", "is_owner"),
        _E.HA_CREDENTIAL_SUPERVISOR: _info(),
        _E.HA_REQUEST_FAILED: _warning("request", "error_code"),
        _E.HA_REQUEST_TIMED_OUT: _warning("request", "timeout_s"),
        _E.HA_EVENT_DROPPED: _warning("error_type"),
        _E.HA_VOICE_BLOCKED: _error("rule_id", "service"),
        _E.HOUSE_SYNC_FINISHED: _info(
            "generation", "entities", "areas", "unreadable", "duration_ms"
        ),
        _E.HOUSE_SYNC_FAILED: _error("error_type"),
        _E.HOUSE_SYNC_STARVED: _warning("consecutive"),
        _E.HOUSE_UNSYNCED: _warning("cause"),
        _E.RESOLVER_RESOLVED: _debug("status", "matched"),
        _E.POLICY_LOADED: _info("serial", "never_rules", "clamps", "routines"),
        _E.POLICY_DECISION: _info(
            "outcome", "tier", "reason", "entity_count", "policy_serial", "confirmed", "dry_run"
        ),
        _E.POLICY_NEVER_BLOCKED: _warning("rule_id", "entity_count"),
        _E.POLICY_CLAMPED: _info("clamp_id"),
        _E.EXECUTOR_FINISHED: _info("executed", "failed", "duration_ms", "replayed", "services"),
        _E.EXECUTOR_CALL_FAILED: _warning("service", "status", "error_code"),
        _E.EXECUTOR_IDEMPOTENCY_CONFLICT: _warning(),
        _E.EXECUTOR_FORGED_APPROVAL: _error(),
        _E.FAST_PATH_PLANNED: _info("outcome", "source", "intent", "candidates", "kept", "retry"),
        _E.UNDO_REMEMBERED: _info("outcome", "entity_count"),
        _E.MUTING_REMEMBERED: _info("outcome", "entity_count"),
        _E.CHALLENGE_MINTED: _info("kind", "entity_count", "ttl_s"),
        _E.CHALLENGE_SUPERSEDED: _info("kind"),
        _E.CHALLENGE_REFUSED: _warning("reason"),
        _E.CHALLENGE_CONSUMED: _info("kind", "rounds", "waited_ms"),
        _E.CHALLENGE_EXPIRED: _info("kind", "rounds"),
        _E.CHALLENGE_DECLINED: _info("kind"),
        _E.WITNESS_EVIDENCE_ACCEPTED: _info("evidence_kind"),
        _E.WITNESS_EVIDENCE_REJECTED: _warning("evidence_kind", "verdict"),
        _E.WITNESS_SOURCE_FAILED: _error("error_type", "evidence_kind"),
        _E.TAINT_RAISED: _info("cause"),
        _E.TAINT_CLAIM_CONTRADICTED: _warning(),
        _E.RATELIMIT_LIMITED: _warning("bucket"),
        _E.ANNOUNCE_PULLED: _info("clients", "length"),
        _E.ANNOUNCE_DROPPED: _info("reason"),
        _E.OUTBOX_QUEUED: _info("priority", "tainted", "ttl_s"),
        _E.OUTBOX_DELIVERED: _info("items", "tainted"),
        _E.OUTBOX_ACKED: _info("result"),
        _E.OUTBOX_EXPIRED: _info("items"),
        _E.OUTBOX_STORE_FAILED: _error("operation", "error_type"),
        _E.OUTBOX_STORE_REPAIRED: _warning("lines", "tidied"),
        _E.AUDIT_WRITE_FAILED: _error("kind", "error_type"),
        _E.AUDIT_HISTORY_DROPPED: _warning("age_s"),
        _E.AUDIT_WORDS_FORGOTTEN: _info("lines"),
        _E.AUDIT_WORDS_FAILED: _error("error_type"),
        _E.KEYS_LOADED: _info("serial", "clients", "all_area_clients"),
        _E.KEYS_LOAD_FAILED: _error("error_type"),
        _E.KEYS_EXPIRING: _warning("key_owner", "days_left"),
        _E.KEYS_TAKEN_OUT: _info("key_owner", "serial"),
        _E.KEYS_KEPT_OUT: _error("key_owner", "serial"),
        _E.KEYS_KEPT_SUSPENDED: _error("key_owner", "serial"),
        _E.KEYS_MEMORY_FAILED: _error("operation", "error_type"),
        _E.NODE_HELLO: _info(
            "node_name", "node_version", "contract_min", "contract_max", "compatible"
        ),
        _E.READS_ANSWERED: _debug("kind", "entities", "source"),
        _E.OPERATOR_READ: _info("rows", "redacted", "transcripts"),
        _E.HOUSEHOLD_AGENDA_READ: _info("items", "unresolved"),
        _E.HOUSEHOLD_NOTES_SEARCHED: _info("items", "truncated", "unreadable"),
        _E.HOUSEHOLD_NOTES_READ: _info("source"),
        _E.HOUSEHOLD_NOTES_APPENDED: _info(),
        _E.HOUSEHOLD_NOTES_SHARED_DIRECTORY: _warning(),
        _E.HOUSEHOLD_TODO_READ: _info("items", "truncated"),
        _E.HOUSEHOLD_TODO_ADDED: _info(),
        _E.HOUSEHOLD_TODO_COMPLETED: _info(),
        _E.HOUSEHOLD_PHONE_SENT: _info(),
        _E.HOUSEHOLD_MAIL_INGESTED: _info(),
        _E.HOUSEHOLD_MAIL_REJECTED: _warning("reason"),
        _E.HOUSEHOLD_MAIL_POLL_FAILED: _warning("error_type", "retry_in_s"),
        _E.SCENES_LOADED: _info("items"),
        _E.SCENES_SAVED: _info("entity_count", "replaced"),
        _E.SCENES_STORE_FAILED: _error("operation", "error_type"),
        _E.TELEMETRY_EXPORT_FAILED: _warning("exporter", "error_type"),
        _E.HOUSEHOLD_SPEECH_STARTED: _info(),
    }
)
"""Level and allowed fields of every event. Complete: a test asserts each `LogEvent` is here."""


class SpanName(StrEnum):
    """Every span of v0.1. The value is the span name as it appears in a trace."""

    HTTP_REQUEST = "http.request"
    TOOL_CALL = "tool.call"
    RESOLVER_RESOLVE = "resolver.resolve"
    POLICY_EVALUATE = "policy.evaluate"
    FAST_PATH_PLAN = "fast_path.plan"
    CHALLENGE_WAIT = "challenge.wait"
    EXECUTOR_EXECUTE = "executor.execute"
    EXECUTOR_CALL = "executor.call"
    HA_REQUEST = "ha.request"
    HOUSE_SYNC = "house.sync"
    HOUSEHOLD_MAIL_POLL = "household.mail.poll"


_N = SpanName

SPANS: Mapping[SpanName, frozenset[str]] = MappingProxyType(
    {
        _N.HTTP_REQUEST: frozenset({"mount", "status_class"}),
        _N.TOOL_CALL: frozenset({"status", "reason"}),
        _N.RESOLVER_RESOLVE: frozenset({"status", "matched"}),
        _N.POLICY_EVALUATE: frozenset({"outcome", "tier", "reason", "entity_count"}),
        _N.FAST_PATH_PLAN: frozenset({"outcome", "source"}),
        _N.CHALLENGE_WAIT: frozenset({"kind", "outcome"}),
        _N.EXECUTOR_EXECUTE: frozenset({"entity_count", "executed", "failed", "replayed"}),
        _N.EXECUTOR_CALL: frozenset({"service", "status"}),
        _N.HA_REQUEST: frozenset({"request", "result"}),
        _N.HOUSE_SYNC: frozenset({"generation", "entities", "result"}),
        _N.HOUSEHOLD_MAIL_POLL: frozenset({"candidates", "kept"}),
    }
)
"""The only attribute names each span may carry, besides the bound context."""

CONTEXT_KEYS = frozenset(key.value for key in ContextKey)
"""The names `Telemetry.bound` accepts."""


def check_event(event: LogEvent, fields: Mapping[str, object]) -> None:
    """Raise `TelemetryContractError` when a field is undeclared or wrongly typed."""
    _check_names(f"event {event.value}", set(fields), LOG_EVENTS[event].fields)
    check_values(f"event {event.value}", fields)


def check_span(name: SpanName, attributes: Mapping[str, object]) -> None:
    """Raise `TelemetryContractError` when an attribute is undeclared or wrongly typed."""
    _check_names(f"span {name.value}", set(attributes), SPANS[name])
    check_values(f"span {name.value}", attributes)


def check_context(context: Mapping[str, object]) -> None:
    """Raise `TelemetryContractError` when `context` has a key that is not a `ContextKey`."""
    _check_names("bound context", set(context), CONTEXT_KEYS)


def _check_names(what: str, given: set[str], declared: frozenset[str]) -> None:
    unknown = sorted(given - declared)
    if unknown:
        raise TelemetryContractError(f"{what}: undeclared {unknown}; add them to the catalogue")


type TelemetryValue = str | int | float | bool | Enum | Sequence[str] | None
"""What a log field or span attribute may hold. Never a secret, never what a person said."""


class Span(Protocol):
    """A unit of work in progress, as handed out by `Telemetry.span`."""

    def set(self, **attributes: TelemetryValue) -> None:
        """Add attributes learned while the work ran; only those the catalogue declares for it."""
        ...


class Telemetry(Protocol):
    """Structured logs, traces and metrics behind one small interface.

    All methods are synchronous, cheap and never raise in production. None may be given a secret,
    a token, audio, or free text from a person or a third party (docs/TELEMETRY.md section 6).
    """

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        """Write one structured log line, at the level the catalogue fixes.

        Bound context (see `bound`) is added automatically; do not pass it again.
        """
        ...

    def span(self, name: SpanName, /, **attributes: TelemetryValue) -> AbstractContextManager[Span]:
        """Open a span around a unit of work; it nests under whichever span is current.

        An exception passing through marks the span failed and is re-raised untouched.
        Cancellation passes through as cancellation, not as a failure.
        """
        ...

    def count(self, metric: MetricName, amount: float = 1.0, /, **labels: LabelValue) -> None:
        """Add `amount` to a counter. Exactly the labels the catalogue declares must be given."""
        ...

    def observe(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Record one value (in the metric's base unit, seconds for durations) in a histogram."""
        ...

    def gauge(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Set a gauge to `value`."""
        ...

    def bound(self, **context: str) -> AbstractContextManager[None]:
        """Bind context identifiers for the enclosed block, for this task and those it starts.

        Keys are the values of `ContextKey`. Bind each once, where it becomes known.
        """
        ...

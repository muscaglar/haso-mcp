"""Ports: the small `typing.Protocol`s between the parts of haso-mcp, and the errors they raise.

Other packages import from THIS package, never from its modules; the modules import each other by
full path. Every port has a test double in `haso_house.testing`.
"""

from haso_house.ports.actuation_path import (
    ActionRunner,
    ChallengeError,
    ChallengeExpiredError,
    ChallengeLedger,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
    EvidenceInbox,
    HouseNotSyncedError,
    HouseView,
    IdempotencyConflictError,
    PolicyDecider,
    PolicyExplainer,
    TargetLookup,
    UtterancePlanner,
    WitnessSource,
)
from haso_house.ports.admission import CallGuard, ClientDirectory, RateLimiter, TaintLedger
from haso_house.ports.application import (
    AgendaUseCase,
    ControlUseCase,
    ExplainUseCase,
    FastPathUseCase,
    NodeUseCase,
    NotesUseCase,
    OperatorUseCase,
    ReadUseCase,
    ResourceRefusedError,
    TodoUseCase,
    WeatherUseCase,
)
from haso_house.ports.clock import Clock, IdSource, wait_at_most
from haso_house.ports.ha import (
    ActuationBlockedError,
    DiagnosticsReader,
    HaLink,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseEventListener,
    HouseUnavailableError,
    NeverTierError,
    RecorderReader,
    SentenceRecogniser,
    ServiceCaller,
    StateFeed,
    UnauditedTargetError,
    Unsubscribe,
    WeatherReader,
    WitnessFeed,
)
from haso_house.ports.stores import (
    AUDIT_WRITE_LIMIT_S,
    AnnouncementQueue,
    AuditCoalescer,
    AuditReadError,
    AuditSink,
    AuditWriteError,
    KeySource,
    KeySourceError,
    OutboxAccessError,
    OutboxCue,
    OutboxFullError,
    OutboxStore,
    OutboxStoreError,
    Outgoing,
    record_all_within,
    record_within,
)
from haso_house.ports.telemetry import (
    CONTEXT_KEYS,
    LOG_EVENTS,
    SPANS,
    LogEvent,
    LogLevel,
    Span,
    SpanName,
    Telemetry,
    TelemetryValue,
    check_context,
    check_event,
    check_span,
)
from haso_house.ports.telemetry_fields import (
    FIELD_TYPES,
    MAX_TOKEN_LENGTH,
    AnnounceOutcome,
    AuthFailure,
    ChallengeEvent,
    ConfigSource,
    ContextKey,
    ErrorEvent,
    EvidenceVerdict,
    Exporter,
    FastPathOutcome,
    Flag,
    GateRule,
    MailVerdict,
    Number,
    OutboxEvent,
    PolicyLayer,
    ReadSource,
    RequestResult,
    StateRejection,
    StatusClass,
    StoreOperation,
    SyncResult,
    TelemetryContractError,
    Token,
    TokenList,
    UndoOutcome,
    UnsyncCause,
    WaitOutcome,
    Whole,
    check_values,
    crash_site,
    fits,
)
from haso_house.ports.telemetry_metrics import (
    METRICS,
    LabelType,
    LabelValue,
    MetricKind,
    MetricName,
    MetricSpec,
    check_metric,
    label_text,
)

__all__ = [
    # clock and ids
    "Clock", "IdSource", "wait_at_most",
    # telemetry: the port, log events and spans
    "CONTEXT_KEYS", "LOG_EVENTS", "SPANS", "LogEvent", "LogLevel", "Span", "SpanName",
    "Telemetry", "TelemetryValue", "check_context", "check_event", "check_span",
    # telemetry: metrics
    "METRICS", "LabelType", "LabelValue", "MetricKind", "MetricName", "MetricSpec",
    "check_metric", "label_text",
    # telemetry: label vocabularies and field types
    "FIELD_TYPES", "MAX_TOKEN_LENGTH", "AnnounceOutcome", "AuthFailure", "ChallengeEvent",
    "ConfigSource", "ContextKey", "ErrorEvent", "EvidenceVerdict", "Exporter",
    "FastPathOutcome", "Flag", "GateRule", "MailVerdict", "Number", "OutboxEvent",
    "PolicyLayer", "ReadSource", "RequestResult", "StateRejection", "StatusClass",
    "StoreOperation", "SyncResult", "TelemetryContractError", "Token", "TokenList",
    "UndoOutcome", "UnsyncCause", "WaitOutcome", "Whole", "check_values", "crash_site", "fits",
    # the Home Assistant link and the role ports
    "ActuationBlockedError", "DiagnosticsReader", "HaLink", "HaRequestFailedError",
    "HaRequestTimeoutError", "HouseError", "HouseEventListener", "HouseUnavailableError",
    "NeverTierError", "RecorderReader", "SentenceRecogniser", "ServiceCaller", "StateFeed",
    "UnauditedTargetError", "Unsubscribe", "WeatherReader", "WitnessFeed",
    # stores and the announcement queue; the bounded audit write and its coalescer
    "AnnouncementQueue", "AuditReadError", "AuditSink", "AuditWriteError", "KeySource",
    "KeySourceError", "OutboxAccessError", "OutboxCue", "OutboxFullError", "OutboxStore",
    "OutboxStoreError",
    "AUDIT_WRITE_LIMIT_S", "AuditCoalescer", "Outgoing", "record_all_within", "record_within",
    # the actuation path, challenges and witnesses
    "ActionRunner", "ChallengeError", "ChallengeExpiredError", "ChallengeLedger",
    "ChallengeMismatchError", "ChallengeRoundsExceededError", "ChallengeUnknownError",
    "EvidenceInbox", "HouseNotSyncedError", "HouseView", "IdempotencyConflictError",
    "PolicyDecider", "PolicyExplainer", "TargetLookup", "UtterancePlanner", "WitnessSource",
    # client state and admission
    "CallGuard", "ClientDirectory", "RateLimiter", "TaintLedger",
    # driving ports (one method per tool)
    "AgendaUseCase", "ControlUseCase", "ExplainUseCase", "FastPathUseCase",
    "NodeUseCase", "NotesUseCase", "OperatorUseCase", "ReadUseCase", "ResourceRefusedError",
    "TodoUseCase", "WeatherUseCase",
]  # fmt: skip

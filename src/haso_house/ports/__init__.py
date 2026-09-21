"""Ports: the interfaces between the parts of haso-mcp, as small `typing.Protocol`s.

DRIVEN ports are what the core needs from the outside world (clock, ids, telemetry, the Home
Assistant link, stores). COLLABORATOR ports are what one core module offers another (the role
ports, the actuation path, admission). DRIVING ports (`application`) are what the core offers an
adapter. Every port has a test double in `haso_house.testing`, and a test asserts the fit. Errors
are defined next to the port that raises them, and the bounded audit write lives beside
`AuditSink` as `wait_at_most` lives beside `Clock`. Other packages import from THIS package, never
from its modules; the modules import each other by full path.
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
    AnnounceUseCase,
    ControlUseCase,
    ExplainUseCase,
    FastPathUseCase,
    NodeUseCase,
    OperatorUseCase,
    ReadUseCase,
    ResourceRefusedError,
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
    UnauditedTargetError,
    Unsubscribe,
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
    AuthFailure,
    ChallengeEvent,
    ConfigSource,
    ContextKey,
    EvidenceVerdict,
    Exporter,
    FastPathOutcome,
    Flag,
    GateRule,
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
    UnsyncCause,
    WaitOutcome,
    Whole,
    check_values,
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
    "FIELD_TYPES", "MAX_TOKEN_LENGTH", "AuthFailure", "ChallengeEvent", "ConfigSource",
    "ContextKey", "EvidenceVerdict", "Exporter", "FastPathOutcome", "Flag", "GateRule",
    "Number", "OutboxEvent", "PolicyLayer", "ReadSource", "RequestResult", "StateRejection",
    "StatusClass", "StoreOperation", "SyncResult", "TelemetryContractError", "Token",
    "TokenList", "UnsyncCause", "WaitOutcome", "Whole", "check_values", "fits",
    # the Home Assistant link and the role ports
    "ActuationBlockedError", "DiagnosticsReader", "HaLink", "HaRequestFailedError",
    "HaRequestTimeoutError", "HouseError", "HouseEventListener", "HouseUnavailableError",
    "NeverTierError", "RecorderReader", "SentenceRecogniser", "ServiceCaller",
    "UnauditedTargetError", "Unsubscribe", "WitnessFeed",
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
    "AnnounceUseCase", "ControlUseCase", "ExplainUseCase", "FastPathUseCase", "NodeUseCase",
    "OperatorUseCase", "ReadUseCase", "ResourceRefusedError",
]  # fmt: skip

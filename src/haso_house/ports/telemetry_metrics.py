"""The catalogue of metrics. Mirrors docs/TELEMETRY.md; a meta-test keeps them equal.

A label's values must be an enum or a `bool`, so that an entity id, a sentence or a client's name
can never become a label. `/metrics` needs no key, so nothing here says WHO did something, and
nothing counts confirmations or button presses, whose timing tells when people are at home.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from types import MappingProxyType

from haso_house.domain import (
    AuditKind,
    CallStatus,
    ClientKind,
    DecisionOutcome,
    EntryPoint,
    EnvelopeStatus,
    HaRequestKind,
    HouseService,
    InvalidValueError,
    LinkDownReason,
    Mount,
    RateBucket,
    ReasonCode,
    TaintCause,
    Tier,
)
from haso_house.ports.telemetry_fields import (
    AnnounceOutcome,
    AuthFailure,
    ErrorEvent,
    Exporter,
    FastPathOutcome,
    GateRule,
    MailVerdict,
    OutboxEvent,
    PolicyLayer,
    RequestResult,
    StateRejection,
    StatusClass,
    SyncResult,
    TelemetryContractError,
)

type LabelType = type[Enum] | type[bool]
type LabelValue = Enum | bool | None

_NO_LABELS: Mapping[str, LabelType] = MappingProxyType({})


class MetricKind(StrEnum):
    """The three instrument types."""

    COUNTER = "counter"
    HISTOGRAM = "histogram"
    GAUGE = "gauge"


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """One metric: its instrument, unit and labels.

    Raises:
        InvalidValueError: A label whose type is neither an enum nor `bool`.
    """

    kind: MetricKind
    unit: str
    labels: Mapping[str, LabelType] = field(default=_NO_LABELS)

    def __post_init__(self) -> None:
        free = [name for name, kind in self.labels.items() if not _is_label_type(kind)]
        if free:
            raise InvalidValueError(f"a label must be an enum or a bool: {free}")


def _is_label_type(kind: object) -> bool:
    """Whether `kind` may type a label: a bool or an enum, never free text. Checked at run time."""
    return kind is bool or (isinstance(kind, type) and issubclass(kind, Enum))


class MetricName(StrEnum):
    """Every metric of v0.1. The value is the Prometheus name."""

    HTTP_REQUESTS = "haso_http_requests_total"
    GATE_REFUSALS = "haso_gate_refusals_total"
    AUTH_FAILURES = "haso_auth_failures_total"
    TOOL_CALLS = "haso_tool_calls_total"
    TOOL_CALL_DURATION = "haso_tool_call_duration_seconds"
    TOOL_REFUSALS = "haso_tool_refusals_total"
    TOOL_DENIALS = "haso_tool_denials_total"
    STATE_REJECTIONS = "haso_confirmation_state_rejections_total"
    POLICY_DECISIONS = "haso_policy_decisions_total"
    POLICY_EVALUATE_DURATION = "haso_policy_evaluate_duration_seconds"
    NEVER_BLOCKS = "haso_never_blocks_total"
    RESOLVER_DURATION = "haso_resolver_duration_seconds"
    EXECUTOR_CALLS = "haso_executor_calls_total"
    EXECUTOR_DURATION = "haso_executor_duration_seconds"
    IDEMPOTENT_REPLAYS = "haso_idempotent_replays_total"
    TAINT_RAISED = "haso_taint_raised_total"
    TAINT_CONTRADICTIONS = "haso_taint_contradictions_total"
    RATE_LIMITED = "haso_rate_limited_total"
    FAST_PATH = "haso_fast_path_total"
    HA_LINK_UP = "haso_ha_link_up"
    HA_RECONNECTS = "haso_ha_reconnects_total"
    HA_REQUESTS = "haso_ha_requests_total"
    HA_REQUEST_DURATION = "haso_ha_request_duration_seconds"
    HOUSE_ENTITIES = "haso_house_entities"
    HOUSE_SNAPSHOT_AGE = "haso_house_snapshot_age_seconds"
    HOUSE_SYNCS = "haso_house_syncs_total"
    ANNOUNCEMENTS_PULLED = "haso_announcements_pulled_total"
    OUTBOX_ITEMS = "haso_outbox_items_total"
    OUTBOX_DEPTH = "haso_outbox_depth"
    AUDIT_RECORDS = "haso_audit_records_total"
    AUDIT_WRITE_FAILURES = "haso_audit_write_failures_total"
    AUDIT_WRITE_DURATION = "haso_audit_write_duration_seconds"
    KEY_DAYS_UNTIL_EXPIRY = "haso_key_days_until_expiry"
    NODE_HELLOS = "haso_node_hellos_total"
    HOUSEHOLD_MAIL = "haso_household_mail_total"
    HOUSEHOLD_MAIL_POLL_FAILURES = "haso_household_mail_poll_failures_total"
    TELEMETRY_EXPORT_FAILURES = "haso_telemetry_export_failures_total"
    ERROR_EVENTS = "haso_error_events_total"
    CONTRACT_VERSION = "haso_contract_version"


_M = MetricName


def _counter(**label_types: LabelType) -> MetricSpec:
    return MetricSpec(MetricKind.COUNTER, "1", MappingProxyType(label_types))


def _seconds(**label_types: LabelType) -> MetricSpec:
    return MetricSpec(MetricKind.HISTOGRAM, "s", MappingProxyType(label_types))


def _gauge(unit: str, **label_types: LabelType) -> MetricSpec:
    return MetricSpec(MetricKind.GAUGE, unit, MappingProxyType(label_types))


METRICS: Mapping[MetricName, MetricSpec] = MappingProxyType(
    {
        _M.HTTP_REQUESTS: _counter(mount=Mount, status_class=StatusClass),
        _M.GATE_REFUSALS: _counter(mount=Mount, rule=GateRule),
        _M.AUTH_FAILURES: _counter(mount=Mount, failure=AuthFailure),
        _M.TOOL_CALLS: _counter(tool=EntryPoint, status=EnvelopeStatus, client_kind=ClientKind),
        _M.TOOL_CALL_DURATION: _seconds(tool=EntryPoint),
        _M.TOOL_REFUSALS: _counter(tool=EntryPoint, reason=ReasonCode),
        _M.TOOL_DENIALS: _counter(mount=Mount),
        _M.STATE_REJECTIONS: _counter(cause=StateRejection),
        _M.POLICY_DECISIONS: _counter(
            tool=EntryPoint, tier=Tier, outcome=DecisionOutcome, dry_run=bool
        ),
        _M.POLICY_EVALUATE_DURATION: _seconds(),
        _M.NEVER_BLOCKS: _counter(layer=PolicyLayer),
        _M.RESOLVER_DURATION: _seconds(),
        _M.EXECUTOR_CALLS: _counter(service=HouseService, status=CallStatus),
        _M.EXECUTOR_DURATION: _seconds(),
        _M.IDEMPOTENT_REPLAYS: _counter(),
        _M.TAINT_RAISED: _counter(cause=TaintCause),
        _M.TAINT_CONTRADICTIONS: _counter(),
        _M.RATE_LIMITED: _counter(bucket=RateBucket, client_kind=ClientKind),
        _M.FAST_PATH: _counter(outcome=FastPathOutcome),
        _M.HA_LINK_UP: _gauge("1"),
        _M.HA_RECONNECTS: _counter(cause=LinkDownReason),
        _M.HA_REQUESTS: _counter(request=HaRequestKind, result=RequestResult),
        _M.HA_REQUEST_DURATION: _seconds(request=HaRequestKind),
        _M.HOUSE_ENTITIES: _gauge("1"),
        _M.HOUSE_SNAPSHOT_AGE: _gauge("s"),
        _M.HOUSE_SYNCS: _counter(result=SyncResult),
        _M.ANNOUNCEMENTS_PULLED: _counter(outcome=AnnounceOutcome),
        _M.OUTBOX_ITEMS: _counter(event=OutboxEvent),
        _M.OUTBOX_DEPTH: _gauge("1"),
        _M.AUDIT_RECORDS: _counter(kind=AuditKind),
        _M.AUDIT_WRITE_FAILURES: _counter(),
        _M.AUDIT_WRITE_DURATION: _seconds(),
        _M.KEY_DAYS_UNTIL_EXPIRY: _gauge("d"),
        _M.NODE_HELLOS: _counter(compatible=bool),
        _M.HOUSEHOLD_MAIL: _counter(verdict=MailVerdict),
        _M.HOUSEHOLD_MAIL_POLL_FAILURES: _counter(),
        _M.TELEMETRY_EXPORT_FAILURES: _counter(exporter=Exporter),
        _M.ERROR_EVENTS: _counter(event=ErrorEvent),
        _M.CONTRACT_VERSION: _gauge("1"),
    }
)
"""Instrument, unit and label types of every metric. Complete: a test asserts each name is here."""


def label_text(value: LabelValue) -> str:
    """Return the text a label value is exported as.

    None becomes `none`, a bool `true` or `false`, a `HouseService` its dotted name (the
    spelling of `services` and of the audit record), a string enum its value, and any other enum
    its lower-cased member name.
    """
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, HouseService):
        return value.dotted
    return value.value if isinstance(value, StrEnum) else value.name.lower()


def check_metric(metric: MetricName, kind: MetricKind, given: Mapping[str, LabelValue]) -> None:
    """Raise `TelemetryContractError` unless `given` fits the catalogue entry of `metric`.

    That is: the same instrument, exactly the declared label names, each value None or of its type.
    """
    spec = METRICS[metric]
    if spec.kind is not kind:
        raise TelemetryContractError(f"{metric.value} is a {spec.kind.value}, not a {kind.value}")
    if set(given) != set(spec.labels):
        raise TelemetryContractError(
            f"{metric.value}: labels {sorted(given)} given, {sorted(spec.labels)} declared"
        )
    for name, value in given.items():
        if value is not None and not isinstance(value, spec.labels[name]):
            raise TelemetryContractError(
                f"{metric.value}: label {name} must be {spec.labels[name].__name__}"
            )

"""The value type of every log field and span attribute. Mirrors docs/TELEMETRY.md section 3.

Declaring the NAMES of fields is not enough: a field called `service` could still be handed an
entity id, and one called `reason` a sentence. So every name also declares what it may hold: a
closed enum, a number, a flag, or a SHORT token (an exception class name, a rule id). The
recording test double enforces it, which is how redaction rule 2 of docs/TELEMETRY.md is checked
across every work package instead of being a matter of care.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from types import MappingProxyType
from typing import cast

from haso_house.domain.audit import AuditKind
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.entry_points import Mount, RateBucket
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.errors import HasoError
from haso_house.domain.evidence import EvidenceKind
from haso_house.domain.execution import CallStatus
from haso_house.domain.ha_requests import HaRequestKind
from haso_house.domain.house_events import LinkDownReason
from haso_house.domain.outbox import AckResult, OutboxPriority
from haso_house.domain.readings import QueryKind
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import RecognitionSource
from haso_house.domain.resolution import ResolutionStatus
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.domain.turn import TaintCause
from haso_house.ports import telemetry_labels as labels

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

_L = labels
_WHOLE_FIELDS = (
    "areas", "attempt", "candidates", "clamps", "clients", "clients_serial", "contract",
    "contract_max", "contract_min", "entities", "entity_count", "executed", "failed", "generation",
    "items", "kept", "matched", "never_rules", "policy_serial", "redacted", "rounds", "routines",
    "rows", "serial",
)  # fmt: skip
_NUMBER_FIELDS = (
    "days_left", "duration_ms", "retry_in_s", "seconds", "timeout_s", "ttl_s", "waited_ms",
)  # fmt: skip
_FLAG_FIELDS = ("compatible", "confirmed", "replayed", "tainted")
_TOKEN_FIELDS = (
    "clamp_id", "error_code", "error_type", "ha_version", "intent", "key_owner", "mode",
    "node_name", "node_version", "rule_id", "version",
)  # fmt: skip
_ENUM_FIELDS: Mapping[str, tuple[type[Enum], ...]] = {
    "bucket": (RateBucket,),
    "cause": (LinkDownReason, TaintCause, _L.UnsyncCause, _L.StateRejection),
    "evidence_kind": (EvidenceKind,),
    "exporter": (_L.Exporter,),
    "failure": (_L.AuthFailure,),
    "kind": (ConfirmationKind, AuditKind, QueryKind),
    "mount": (Mount,),
    "operation": (_L.StoreOperation,),
    "outcome": (DecisionOutcome, _L.FastPathOutcome, _L.WaitOutcome),
    "priority": (OutboxPriority,),
    "reason": (ReasonCode,),
    "request": (HaRequestKind,),
    "result": (AckResult, _L.RequestResult, _L.SyncResult),
    "rule": (_L.GateRule,),
    "service": (HouseService,),
    "source": (_L.ConfigSource, RecognitionSource, _L.ReadSource),
    "status": (EnvelopeStatus, CallStatus, ResolutionStatus),
    "status_class": (_L.StatusClass,),
    "tier": (Tier,),
    "verdict": (_L.EvidenceVerdict,),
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

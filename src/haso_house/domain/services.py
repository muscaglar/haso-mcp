"""The frozen table of Home Assistant services, one call of it, and the report of what ran."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import ClassVar

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import (
    EMPTY_OBJECT,
    DecisionId,
    EntityId,
    JsonObject,
    JsonValue,
    entity_domain,
    frozen_object,
    parse_entity_id,
)
from haso_house.domain.lengths import MAX_ROUTINE_MINUTES

# ------------------------------------------------------------------------------------------------
# The frozen table of Home Assistant services this server is able to call, and one call of it.
#
# A security contract: a service that is not a member, or a data key that is not listed, cannot
# be represented. Home Assistant merges a call's target with its data, which is why target keys
# are never data. Adding a member or a key needs a changelog line and a reach-list review.
# ------------------------------------------------------------------------------------------------

TARGET_KEYS = frozenset({"entity_id", "area_id", "device_id", "label_id", "floor_id"})
"""Keys Home Assistant reads as a call's TARGET; never accepted as service data."""

HVAC_MODES = frozenset({"off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"})
"""Home Assistant's climate modes; the only words `hvac_mode` may hold."""


class HouseService(Enum):
    """Every (domain, service) pair the actuation path may emit."""

    LIGHT_TURN_ON = ("light", "turn_on")
    LIGHT_TURN_OFF = ("light", "turn_off")
    SCENE_TURN_ON = ("scene", "turn_on")
    SCRIPT_TURN_ON = ("script", "turn_on")
    MEDIA_PLAY = ("media_player", "media_play")
    MEDIA_PAUSE = ("media_player", "media_pause")
    MEDIA_STOP = ("media_player", "media_stop")
    MEDIA_NEXT = ("media_player", "media_next_track")
    MEDIA_PREVIOUS = ("media_player", "media_previous_track")
    MEDIA_VOLUME_SET = ("media_player", "volume_set")
    MEDIA_VOLUME_MUTE = ("media_player", "volume_mute")
    CLIMATE_SET_TEMPERATURE = ("climate", "set_temperature")
    CLIMATE_SET_HVAC_MODE = ("climate", "set_hvac_mode")
    COVER_OPEN = ("cover", "open_cover")
    COVER_CLOSE = ("cover", "close_cover")
    COVER_STOP = ("cover", "stop_cover")
    COVER_SET_POSITION = ("cover", "set_cover_position")
    VACUUM_START = ("vacuum", "start")
    VACUUM_RETURN_TO_BASE = ("vacuum", "return_to_base")

    @property
    def domain(self) -> str:
        """The Home Assistant domain of the service, which is also the domain of its targets."""
        return self.value[0]

    @property
    def service(self) -> str:
        """The service name inside the domain."""
        return self.value[1]

    @property
    def dotted(self) -> str:
        """`domain.service`, for audit records and bounded telemetry labels."""
        return f"{self.value[0]}.{self.value[1]}"


ACTUATABLE_DOMAINS = frozenset(service.domain for service in HouseService)
"""Domains some service of the frozen table can target. No call can name any other entity."""

SCOPE_DOMAINS = ACTUATABLE_DOMAINS - {HouseService.SCRIPT_TURN_ON.domain}
"""Domains a client's scope can grant. A script runs only as a routine, which no scope narrows."""


@dataclass(frozen=True, slots=True)
class DataField:
    """One data key a service accepts: a number in a range, a flag, one of a few words, or a list.

    The ranges are sanity bounds for every house; the owner's tighter bounds are policy clamps.
    `low == high == 0` means the field is not a number. With `size`, the value is a list of that
    many WHOLE numbers, each inside the range (a colour's red, green and blue). `whole` is ONE
    such number (a script's minutes).
    """

    low: float = 0.0
    high: float = 0.0
    flag: bool = False
    words: frozenset[str] = frozenset()
    required: bool = True
    size: int = 0
    whole: bool = False

    def accepts(self, value: JsonValue) -> bool:
        """Whether `value` has this field's type and lies inside its range."""
        if self.flag:
            return isinstance(value, bool)
        if self.words:
            return isinstance(value, str) and value in self.words
        if self.size:
            return self._holds(value)
        if isinstance(value, bool) or not isinstance(value, int if self.whole else int | float):
            return False
        return self.low <= value <= self.high

    def _holds(self, value: JsonValue) -> bool:
        if not isinstance(value, list | tuple) or len(value) != self.size:
            return False
        return all(
            isinstance(item, int) and not isinstance(item, bool) and self.low <= item <= self.high
            for item in value
        )


_S = HouseService
_NO_DATA: Mapping[str, DataField] = MappingProxyType({})
_WITH_DATA: Mapping[HouseService, Mapping[str, DataField]] = {
    _S.LIGHT_TURN_ON: {
        "brightness_pct": DataField(0, 100, required=False),
        "color_temp_kelvin": DataField(1000, 10000, required=False),
        "rgb_color": DataField(0, 255, required=False, size=3),
    },
    _S.MEDIA_VOLUME_SET: {"volume_level": DataField(0, 1)},
    _S.MEDIA_VOLUME_MUTE: {"is_volume_muted": DataField(flag=True)},
    _S.CLIMATE_SET_TEMPERATURE: {"temperature": DataField(-30, 120)},
    _S.CLIMATE_SET_HVAC_MODE: {"hvac_mode": DataField(words=HVAC_MODES)},
    _S.COVER_SET_POSITION: {"position": DataField(0, 100)},
    _S.SCRIPT_TURN_ON: {"minutes": DataField(1, MAX_ROUTINE_MINUTES, required=False, whole=True)},
}

SERVICE_DATA: Mapping[HouseService, Mapping[str, DataField]] = MappingProxyType(
    {service: MappingProxyType(dict(_WITH_DATA.get(service, _NO_DATA))) for service in _S}
)
"""The ONLY data keys each service may carry, in Home Assistant's own field names.

A script's `minutes` is no field of `script.turn_on`: the codec hands it to the script as its one
variable. Complete: every `HouseService` has an entry, most of them empty.
"""


@dataclass(frozen=True, slots=True)
class ServiceCall:
    """One service call with explicit targets and data already clamped by policy.

    Raises:
        InvalidValueError: No target, a target outside the service's domain, a data key
            `SERVICE_DATA` does not list, a value outside its field, or a missing required key.
    """

    service: HouseService
    entity_ids: tuple[EntityId, ...]
    data: JsonObject = field(default=EMPTY_OBJECT)

    def __post_init__(self) -> None:
        if not self.entity_ids:
            raise InvalidValueError("a service call needs at least one explicit entity id")
        for entity_id in self.entity_ids:
            if entity_domain(parse_entity_id(entity_id)) != self.service.domain:
                raise InvalidValueError(f"{self.service.dotted} cannot target another domain")
        _check_data(self.service, self.data)
        object.__setattr__(self, "data", _frozen_data(self.data))

    def for_entity(self, entity_id: EntityId) -> ServiceCall:
        """Return the same call narrowed to one of its targets (the executor calls per entity).

        Raises:
            InvalidValueError: `entity_id` is not a target of this call.
        """
        if entity_id not in self.entity_ids:
            raise InvalidValueError("that entity is not a target of this call")
        return ServiceCall(self.service, (entity_id,), self.data)


def _frozen_data(data: JsonObject) -> JsonObject:
    # A list in the data (a colour) is copied into a tuple: what policy checked cannot change.
    return frozen_object(
        {key: tuple(value) if isinstance(value, list) else value for key, value in data.items()}
    )


def _check_data(service: HouseService, data: JsonObject) -> None:
    allowed = SERVICE_DATA[service]
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise InvalidValueError(f"{service.dotted} accepts no data key {unknown}")
    for key, spec in allowed.items():
        if key not in data:
            if spec.required:
                raise InvalidValueError(f"{service.dotted} needs the data key {key!r}")
        elif not spec.accepts(data[key]):
            raise InvalidValueError(f"{service.dotted}: {key!r} is out of range or mistyped")


# ------------------------------------------------------------------------------------------------
# Execution reports: what actually happened to each entity of an approved action.
# ------------------------------------------------------------------------------------------------


class CallStatus(StrEnum):
    """How one entity's service call ended. Bounded, so it is safe as a metric label."""

    EXECUTED = "executed"
    """Home Assistant accepted the call."""

    FAILED = "failed"
    """Home Assistant answered with an error, an undeclared error rose, or the call was cancelled.
    """

    TIMED_OUT = "timed_out"
    """No answer within the per-call timeout. The device may still act later."""

    BLOCKED = "blocked"
    """The actuation facade refused the call on its own re-check. Always a bug upstream."""

    UNAVAILABLE = "unavailable"
    """The connection to Home Assistant was down."""


@dataclass(frozen=True, slots=True)
class EntityOutcome:
    """The result for one entity.

    `error_code` is a short stable code when not EXECUTED, never free text from a third party.
    """

    LOST_AFTER_SENDING: ClassVar[str] = "house_unavailable"
    """The error code of an UNAVAILABLE call whose connection was lost: its outcome is not known.

    The other one, `house_not_synced`, is raised before anything is sent."""

    entity_id: EntityId
    service: HouseService
    status: CallStatus
    error_code: str | None = None

    @property
    def may_have_changed(self) -> bool:
        """Whether the call was accepted, or was sent and never answered: the device may act yet."""
        if self.status is CallStatus.UNAVAILABLE:
            return self.error_code == self.LOST_AFTER_SENDING
        return self.status in (CallStatus.EXECUTED, CallStatus.TIMED_OUT)


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """Everything that happened when an approved action ran; times are UTC.

    `outcomes` has one entry per entity per call, in dispatch order. `replayed` is True for the
    stored report of an earlier identical request: nothing was called again.
    """

    decision_id: DecisionId
    outcomes: tuple[EntityOutcome, ...]
    started_at: datetime
    finished_at: datetime
    replayed: bool = False

    @property
    def executed_ids(self) -> tuple[EntityId, ...]:
        """Entities whose every call was accepted, in order, without duplicates."""
        failed = set(self.failed_ids)
        ordered = dict.fromkeys(outcome.entity_id for outcome in self.outcomes)
        return tuple(entity_id for entity_id in ordered if entity_id not in failed)

    @property
    def failed_ids(self) -> tuple[EntityId, ...]:
        """Entities with at least one call that was not accepted, in order, without duplicates."""
        failed = (o.entity_id for o in self.outcomes if o.status is not CallStatus.EXECUTED)
        return tuple(dict.fromkeys(failed))

    @property
    def touched_ids(self) -> tuple[EntityId, ...]:
        """Entities that changed, or MAY have: a call that ran out of time is often carried out."""
        touched = (o.entity_id for o in self.outcomes if o.may_have_changed)
        return tuple(dict.fromkeys(touched))

    @property
    def is_complete(self) -> bool:
        """True when every call was accepted."""
        return not self.failed_ids

    @property
    def is_total_failure(self) -> bool:
        """True when no entity was changed at all."""
        return not self.executed_ids

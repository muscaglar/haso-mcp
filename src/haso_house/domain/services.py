"""The frozen table of Home Assistant services this server is able to call, and one call of it.

This is a security contract, in two parts. `HouseService` lists EVERY (domain, service) pair that
can ever reach Home Assistant through the actuation path, and `SERVICE_DATA` lists EVERY data key
each of them may carry, with its type and range. A service that is not a member cannot be
represented, and neither can a data key that is not listed. So most of the NEVER list (locks,
alarms, `homeassistant.*`, `hassio.*`, `shell_command.*`, updates, automations, pairing) is
unreachable by construction, and so is widening a call after policy checked it: Home Assistant
merges a call's target with its data, which is why `area_id`, `device_id`, `label_id`, `floor_id`
and `entity_id` are never accepted as data. Adding a member or a key is a contract change: it
needs a changelog line and a review of the reach list.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId, entity_domain, parse_entity_id
from haso_house.domain.json_types import EMPTY_OBJECT, JsonObject, JsonValue, frozen_object

TARGET_KEYS = frozenset({"entity_id", "area_id", "device_id", "label_id", "floor_id"})
"""Keys Home Assistant reads as a call's TARGET. Never accepted as service data.

The codec in `haso_house.ha.commands` refuses them a second time, independently.
"""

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


@dataclass(frozen=True, slots=True)
class DataField:
    """One data key a service accepts: a number in a range, a flag, or one of a few words.

    Exactly one of the three shapes applies. The ranges are sanity bounds that hold for every
    house (a percentage is 0 to 100); the owner's tighter bounds are the clamps of policy.yaml.

    Attributes:
        low: Lowest number accepted (with `high`).
        high: Highest number accepted; `low == high == 0` means the field is not a number.
        flag: True when the value must be a JSON boolean.
        words: The only strings accepted, when the field is a word.
        required: False when the service may be called without the key.
    """

    low: float = 0.0
    high: float = 0.0
    flag: bool = False
    words: frozenset[str] = frozenset()
    required: bool = True

    def accepts(self, value: JsonValue) -> bool:
        """Whether `value` has this field's type and lies inside its range."""
        if self.flag:
            return isinstance(value, bool)
        if self.words:
            return isinstance(value, str) and value in self.words
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
        return self.low <= value <= self.high


_S = HouseService
_NO_DATA: Mapping[str, DataField] = MappingProxyType({})
_WITH_DATA: Mapping[HouseService, Mapping[str, DataField]] = {
    _S.LIGHT_TURN_ON: {"brightness_pct": DataField(0, 100, required=False)},
    _S.MEDIA_VOLUME_SET: {"volume_level": DataField(0, 1)},
    _S.MEDIA_VOLUME_MUTE: {"is_volume_muted": DataField(flag=True)},
    _S.CLIMATE_SET_TEMPERATURE: {"temperature": DataField(-30, 120)},
    _S.CLIMATE_SET_HVAC_MODE: {"hvac_mode": DataField(words=HVAC_MODES)},
    _S.COVER_SET_POSITION: {"position": DataField(0, 100)},
}

SERVICE_DATA: Mapping[HouseService, Mapping[str, DataField]] = MappingProxyType(
    {service: MappingProxyType(dict(_WITH_DATA.get(service, _NO_DATA))) for service in _S}
)
"""The ONLY data keys each service may carry, in Home Assistant's own field names.

Complete: every `HouseService` has an entry, most of them empty. The service table
(`haso_house.service_table`), the codec and the in-memory house all read this one constant, so
they cannot drift apart.
"""


@dataclass(frozen=True, slots=True)
class ServiceCall:
    """One service call with explicit targets.

    Attributes:
        service: A member of the frozen table.
        entity_ids: The exact entities to act on. Never empty, never an area, device or label
            target, never "all", and always of the service's own domain.
        data: Service data (brightness, temperature, position), already clamped by policy. Only
            the keys `SERVICE_DATA` lists for the service, each inside its range.

    Raises:
        InvalidValueError: No target, a target that is not one concrete entity id of the
            service's domain, a data key the service does not list (every target key included),
            a value outside its field, or a required key that is missing.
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
        object.__setattr__(self, "data", frozen_object(self.data))

    def for_entity(self, entity_id: EntityId) -> ServiceCall:
        """Return the same call narrowed to one of its targets (the executor calls per entity)."""
        if entity_id not in self.entity_ids:
            raise InvalidValueError("that entity is not a target of this call")
        return ServiceCall(self.service, (entity_id,), self.data)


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

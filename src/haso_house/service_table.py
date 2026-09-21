"""The service table: what an action kind means for an entity of one domain.

A client asks for a KIND of action (`turn_on`, `set_volume`); Home Assistant wants a service of
the entity's own domain and data in its own field names. This module is the one place where the
first becomes the second, and it is pure: no I/O, no clock, no telemetry.

It is a security boundary in three ways. It can only answer with a member of `HouseService`, so
no lock, alarm, update or `homeassistant.*` service can come out of it. It never answers
`script.turn_on`: a script can do anything, so scripts are reached through `run_routine` alone
(`routine_service`). And it builds service data from `SERVICE_DATA` and nothing else: the field
name is read from that constant, the value is checked against that constant's range, and whatever
does not fit is answered None. It refuses rather than repairs: bringing a number inside the
owner's bounds is the job of the clamps (`haso_house.policy.transforms`), which run BEFORE this
table because they work in the unit of the action's value (percent for a volume).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from haso_house.domain.actions import ActionKind
from haso_house.domain.json_types import JsonObject, JsonValue, frozen_object
from haso_house.domain.services import HVAC_MODES, SERVICE_DATA, DataField, HouseService

_PERCENT = 100.0

_PERCENT_UNITS = frozenset({"%", "percent", "per cent", "percentage", "pct"})
"""Spellings of the one unit a brightness, a volume and a cover position are given in."""

_DEGREE_UNITS = frozenset({"°", "deg", "degree", "degrees"})
_CELSIUS_UNITS = frozenset({"°c", "c", "celsius", "degrees c", "degrees celsius"})
_FAHRENHEIT_UNITS = frozenset({"°f", "f", "fahrenheit", "degrees f", "degrees fahrenheit"})
_SCALES = (_CELSIUS_UNITS, _FAHRENHEIT_UNITS)
_TEMPERATURE_UNITS = _DEGREE_UNITS | _CELSIUS_UNITS | _FAHRENHEIT_UNITS
"""Spellings of a temperature unit: degrees of no named scale, of Celsius and of Fahrenheit.

A set-point is always sent in the house's own unit (see `ActionKind`) and the table never
converts. A unit is checked for being a temperature at all, so that "50 %" is never sent as fifty
degrees. A unit that names a scale is also checked against the house's unit when the caller knows
it, so that "70 °F" is never sent as seventy degrees Celsius.
"""


@dataclass(frozen=True, slots=True)
class PlannedService:
    """The service an action becomes for one domain, with its data. Targets are added later.

    Attributes:
        service: A member of the frozen table; never `SCRIPT_TURN_ON`.
        data: Service data in Home Assistant's field names: only keys `SERVICE_DATA` lists for
            the service, each inside its range. Read-only.
    """

    service: HouseService
    data: JsonObject

    def __post_init__(self) -> None:
        object.__setattr__(self, "data", frozen_object(self.data))


@dataclass(frozen=True, slots=True)
class _Asked:
    """What a request says about one datum, and the unit the house measures temperature in."""

    value: float | str | None
    unit: str | None
    house_temperature_unit: str | None


type _Reader = Callable[[_Asked], JsonValue | None]
"""Turns what was asked into the one datum a service carries; None refuses."""


def _number(value: float | str | None) -> float | None:
    # A number given as text is refused, not parsed: the clamps only ever see real numbers, so a
    # string that turned into a number here would reach the house without having been clamped.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value)
    except OverflowError:  # an integer too large for a float is no percentage and no set-point
        return None


def _spelling(unit: str) -> str:
    return unicodedata.normalize("NFKC", unit).strip().lower()


def _unit_fits(unit: str | None, accepted: frozenset[str]) -> bool:
    if unit is None or not unit.strip():
        return True
    return _spelling(unit) in accepted


def _scale_fits(unit: str | None, house_unit: str | None) -> bool:
    # "degrees", like no unit at all, means the house's own scale. A unit that names a scale has to
    # name the house's. A house unit this table cannot read vouches for neither scale.
    if unit is None or house_unit is None:
        return True
    named = next((scale for scale in _SCALES if _spelling(unit) in scale), None)
    return named is None or _spelling(house_unit) in named


def _percent(asked: _Asked) -> float | None:
    return _number(asked.value) if _unit_fits(asked.unit, _PERCENT_UNITS) else None


def _percent_as_fraction(asked: _Asked) -> float | None:
    percent = _percent(asked)
    return None if percent is None else percent / _PERCENT


def _degrees(asked: _Asked) -> float | None:
    fits = _unit_fits(asked.unit, _TEMPERATURE_UNITS) and _scale_fits(
        asked.unit, asked.house_temperature_unit
    )
    return _number(asked.value) if fits else None


def _hvac_word(asked: _Asked) -> str | None:
    if not isinstance(asked.value, str):
        return None
    word = asked.value.strip().lower().replace(" ", "_").replace("-", "_")
    return word if word in HVAC_MODES else None


def _muted(_asked: _Asked) -> bool:
    return True


def _unmuted(_asked: _Asked) -> bool:
    return False


_K = ActionKind
_S = HouseService

_ROWS: tuple[tuple[ActionKind, HouseService, _Reader | None], ...] = (
    (_K.TURN_ON, _S.LIGHT_TURN_ON, None),
    (_K.TURN_ON, _S.SCENE_TURN_ON, None),
    (_K.TURN_OFF, _S.LIGHT_TURN_OFF, None),
    (_K.SET_BRIGHTNESS, _S.LIGHT_TURN_ON, _percent),
    (_K.SET_TEMPERATURE, _S.CLIMATE_SET_TEMPERATURE, _degrees),
    (_K.SET_HVAC_MODE, _S.CLIMATE_SET_HVAC_MODE, _hvac_word),
    (_K.SET_VOLUME, _S.MEDIA_VOLUME_SET, _percent_as_fraction),
    (_K.MUTE, _S.MEDIA_VOLUME_MUTE, _muted),
    (_K.UNMUTE, _S.MEDIA_VOLUME_MUTE, _unmuted),
    (_K.MEDIA_PLAY, _S.MEDIA_PLAY, None),
    (_K.MEDIA_PAUSE, _S.MEDIA_PAUSE, None),
    (_K.MEDIA_STOP, _S.MEDIA_STOP, None),
    (_K.MEDIA_NEXT, _S.MEDIA_NEXT, None),
    (_K.MEDIA_PREVIOUS, _S.MEDIA_PREVIOUS, None),
    (_K.OPEN, _S.COVER_OPEN, None),
    (_K.CLOSE, _S.COVER_CLOSE, None),
    (_K.STOP, _S.COVER_STOP, None),
    (_K.SET_POSITION, _S.COVER_SET_POSITION, _percent),
    (_K.START, _S.VACUUM_START, None),
    (_K.RETURN_TO_BASE, _S.VACUUM_RETURN_TO_BASE, None),
)
"""Every supported pair, written as (kind, service, reader); the domain is the service's own.

A row without a reader is a kind that takes no value; a value sent with it is ignored and never
forwarded. `SCRIPT_TURN_ON` has no row on purpose, and `plan_service` would refuse one anyway.
"""

_TABLE: Mapping[tuple[ActionKind, str], tuple[HouseService, _Reader | None]] = MappingProxyType(
    {(kind, service.domain): (service, reader) for kind, service, reader in _ROWS}
)


def plan_service(
    kind: ActionKind,
    domain: str,
    value: float | str | None,
    unit: str | None,
    *,
    house_temperature_unit: str | None = None,
) -> PlannedService | None:
    """Return the service and data that `kind` means for an entity of `domain`.

    Never raises. The result always constructs a valid `ServiceCall` once targets of `domain` are
    added, because every datum was checked against the same `SERVICE_DATA` that `ServiceCall`
    checks.

    Args:
        kind: What the client asked for.
        domain: The domain of the RESOLVED entity, never of anything the client wrote.
        value: The requested number or word, ALREADY clamped by policy where a clamp applies. A
            percentage for brightness, volume and position; the house's own unit for a
            temperature; a mode word for `set_hvac_mode`.
        unit: The unit `value` was given in, when one was. It is checked, never converted.
        house_temperature_unit: The unit the house measures temperature in, as Home Assistant
            spells it (`°C`, `°F`). With it, a set-point given in the OTHER scale is refused.
            Without it the table cannot tell, and a named scale is taken to be the house's own.

    Returns:
        None when the pair is unsupported (answered `unsupported_action`): an unknown pair, a
        script, a missing or mistyped value, a unit of another dimension or of a scale the house
        does not use, or a value outside its field's range.
    """
    service, reader = _TABLE.get((kind, domain), (None, None))
    if service is None or service is HouseService.SCRIPT_TURN_ON:
        return None
    fields = SERVICE_DATA[service]
    data: dict[str, JsonValue] = {}
    if reader is not None:
        datum = reader(_Asked(value, unit, house_temperature_unit))
        key = _only_key(fields)
        if datum is None or key is None:
            return None
        data[key] = datum
    return PlannedService(service, data) if _fits(fields, data) else None


def routine_service() -> HouseService:
    """Return the service `run_routine` calls on a routine's script.

    This is the only way `script.turn_on` leaves this module. Which scripts may run is decided
    elsewhere: by the routines of policy.yaml, in the policy engine and again in the actuation
    facade (`AuditedTargets`).
    """
    return HouseService.SCRIPT_TURN_ON


def _only_key(fields: Mapping[str, DataField]) -> str | None:
    # Home Assistant's field name comes from SERVICE_DATA, never from a literal here, so the two
    # cannot drift apart. A service that grew a second key needs a decision, not a guess.
    keys = tuple(fields)
    return keys[0] if len(keys) == 1 else None


def _fits(fields: Mapping[str, DataField], data: Mapping[str, JsonValue]) -> bool:
    for key, spec in fields.items():
        if key in data:
            if not spec.accepts(data[key]):
                return False
        elif spec.required:
            return False
    return True

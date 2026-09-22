"""The service table: what an action kind means for an entity of one domain.

Pure, and a security boundary: it answers only members of `HouseService`, never `script.turn_on`
for an action, and builds data from `SERVICE_DATA` alone. It refuses rather than repairs: the
clamps run BEFORE it.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from haso_house.domain import (
    HVAC_MODES,
    SERVICE_DATA,
    ActionKind,
    DataField,
    HouseService,
    JsonObject,
    JsonValue,
    frozen_object,
)

_PERCENT = 100.0

_PERCENT_UNITS = frozenset({"%", "percent", "per cent", "percentage", "pct"})
"""Spellings of the one unit a brightness, a volume and a cover position are given in."""

_TEMPERATURE_UNITS = frozenset(
    {"°", "deg", "degree", "degrees"}
    | {"°c", "c", "celsius", "degrees c", "degrees celsius"}
    | {"°f", "f", "fahrenheit", "degrees f", "degrees fahrenheit"}
)
"""Spellings of a temperature unit.

Checked only for being a temperature at all, so that "50 %" is never sent as fifty degrees; a
named scale is taken to be the house's own, and nothing is converted.
"""


@dataclass(frozen=True, slots=True)
class PlannedService:
    """The service an action becomes for one domain, with its data. Targets are added later.

    `data` is read-only and holds only keys `SERVICE_DATA` lists for the service.
    """

    service: HouseService
    data: JsonObject

    def __post_init__(self) -> None:
        object.__setattr__(self, "data", frozen_object(self.data))


type _Reader = Callable[[float | str | None, str | None], JsonValue | None]
"""Turns the value and unit that were asked into the one datum a service carries; None refuses."""


def finite_number(value: object) -> float | None:
    """Return `value` as a float; None for a flag, text, NaN, an infinity or an oversized integer.

    The clamps read numbers through this same function, so both refuse the same values.
    """
    # A number given as text is refused, not parsed: the clamps only ever see real numbers, so a
    # string that turned into a number here would reach the house without having been clamped.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # an integer too large for a float is no percentage and no set-point
        return None
    return number if math.isfinite(number) else None


def _unit_fits(unit: str | None, accepted: frozenset[str]) -> bool:
    if unit is None or not unit.strip():
        return True
    return unicodedata.normalize("NFKC", unit).strip().lower() in accepted


def _percent(value: float | str | None, unit: str | None) -> float | None:
    return finite_number(value) if _unit_fits(unit, _PERCENT_UNITS) else None


def _percent_as_fraction(value: float | str | None, unit: str | None) -> float | None:
    percent = _percent(value, unit)
    # The range is checked BEFORE dividing: the smallest negative float divides to -0.0, which
    # the field's own 0..1 check would let through.
    return None if percent is None or not 0 <= percent <= _PERCENT else percent / _PERCENT


def _degrees(value: float | str | None, unit: str | None) -> float | None:
    return finite_number(value) if _unit_fits(unit, _TEMPERATURE_UNITS) else None


def _hvac_word(value: float | str | None, _unit: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    word = value.strip().lower().replace(" ", "_").replace("-", "_")
    return word if word in HVAC_MODES else None


def _muted(_value: float | str | None, _unit: str | None) -> bool:
    return True


def _unmuted(_value: float | str | None, _unit: str | None) -> bool:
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

A row without a reader takes no value and forwards none. `SCRIPT_TURN_ON` has no row on purpose.
"""

_TABLE: Mapping[tuple[ActionKind, str], tuple[HouseService, _Reader | None]] = MappingProxyType(
    {(kind, service.domain): (service, reader) for kind, service, reader in _ROWS}
)


def plan_service(
    kind: ActionKind, domain: str, value: float | str | None, unit: str | None
) -> PlannedService | None:
    """Return the service and data that `kind` means for an entity of `domain`. Never raises.

    `domain` is the RESOLVED entity's. `value` is ALREADY clamped: a percentage, the house's own
    temperature unit, or a mode word. `unit` is checked, never converted. None means unsupported:
    an unknown pair, a script, or a value or unit that does not fit.
    """
    service, reader = _TABLE.get((kind, domain), (None, None))
    if service is None or service is HouseService.SCRIPT_TURN_ON:
        return None
    fields = SERVICE_DATA[service]
    data: dict[str, JsonValue] = {}
    if reader is not None:
        datum = reader(value, unit)
        key = _only_key(fields)
        if datum is None or key is None:
            return None
        data[key] = datum
    return PlannedService(service, data) if _fits(fields, data) else None


def domains_of(kind: ActionKind) -> frozenset[str]:
    """Return the domains `kind` has a row for, which is all a DESCRIBED request can mean."""
    return frozenset(domain for (row_kind, domain) in _TABLE if row_kind is kind)


def routine_service() -> HouseService:
    """Return the service `run_routine` calls on a routine's script.

    This is the only way `script.turn_on` leaves this module.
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

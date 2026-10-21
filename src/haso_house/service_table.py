"""The service table: what an action kind means for an entity of one domain.

Pure, and a security boundary: it answers only members of `HouseService`, never `script.turn_on`
for an action, and builds data from `SERVICE_DATA` alone. It refuses rather than repairs: the
clamps run BEFORE it. A `set_light` is planned by `plan_look`, light by light, for what each light
can take of the look.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import NamedTuple

from haso_house.domain import (
    HVAC_MODES,
    SERVICE_DATA,
    ActionKind,
    DataField,
    HouseService,
    JsonObject,
    JsonValue,
    LightLook,
    LookPart,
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


class _Row(NamedTuple):
    """One supported pair: an action kind and the service it means for that service's domain.

    `reader` turns the value that was asked into the datum of `field`, Home Assistant's own name
    for it; a row without a reader takes no value and forwards none.
    """

    kind: ActionKind
    service: HouseService
    reader: _Reader | None = None
    field: str = ""


_K = ActionKind
_S = HouseService

_ROWS: tuple[_Row, ...] = (
    _Row(_K.TURN_ON, _S.LIGHT_TURN_ON),
    _Row(_K.TURN_ON, _S.SCENE_TURN_ON),
    _Row(_K.TURN_OFF, _S.LIGHT_TURN_OFF),
    _Row(_K.SET_BRIGHTNESS, _S.LIGHT_TURN_ON, _percent, "brightness_pct"),
    _Row(_K.SET_LIGHT, _S.LIGHT_TURN_ON),  # planned by `plan_look`, never by `plan_service`
    _Row(_K.SET_TEMPERATURE, _S.CLIMATE_SET_TEMPERATURE, _degrees, "temperature"),
    _Row(_K.SET_HVAC_MODE, _S.CLIMATE_SET_HVAC_MODE, _hvac_word, "hvac_mode"),
    _Row(_K.SET_VOLUME, _S.MEDIA_VOLUME_SET, _percent_as_fraction, "volume_level"),
    _Row(_K.MUTE, _S.MEDIA_VOLUME_MUTE, _muted, "is_volume_muted"),
    _Row(_K.UNMUTE, _S.MEDIA_VOLUME_MUTE, _unmuted, "is_volume_muted"),
    _Row(_K.MEDIA_PLAY, _S.MEDIA_PLAY),
    _Row(_K.MEDIA_PAUSE, _S.MEDIA_PAUSE),
    _Row(_K.MEDIA_STOP, _S.MEDIA_STOP),
    _Row(_K.MEDIA_NEXT, _S.MEDIA_NEXT),
    _Row(_K.MEDIA_PREVIOUS, _S.MEDIA_PREVIOUS),
    _Row(_K.OPEN, _S.COVER_OPEN),
    _Row(_K.CLOSE, _S.COVER_CLOSE),
    _Row(_K.STOP, _S.COVER_STOP),
    _Row(_K.SET_POSITION, _S.COVER_SET_POSITION, _percent, "position"),
    _Row(_K.START, _S.VACUUM_START),
    _Row(_K.RETURN_TO_BASE, _S.VACUUM_RETURN_TO_BASE),
)
"""Every supported pair; the domain is the service's own. `SCRIPT_TURN_ON` has no row on purpose.

A field a row names that `SERVICE_DATA` does not list for its service plans NOTHING: the two can
drift apart only into a refusal, and the pinned tables of the tests see it.
"""

_TABLE: Mapping[tuple[ActionKind, str], _Row] = MappingProxyType(
    {(row.kind, row.service.domain): row for row in _ROWS}
)

_LOOK_FIELDS: Mapping[LookPart, str] = MappingProxyType(
    {
        LookPart.BRIGHTNESS: "brightness_pct",
        LookPart.COLOR_TEMP: "color_temp_kelvin",
        LookPart.COLOR: "rgb_color",
    }
)
"""The field of `light.turn_on` each part of a look is sent in, in Home Assistant's own name."""


def plan_service(
    kind: ActionKind, domain: str, value: float | str | None, unit: str | None
) -> PlannedService | None:
    """Return the service and data that `kind` means for an entity of `domain`. Never raises.

    `domain` is the RESOLVED entity's. `value` is ALREADY clamped: a percentage, the house's own
    temperature unit, or a mode word. `unit` is checked, never converted. None means unsupported:
    an unknown pair, a script, a `set_light` (which `plan_look` plans), or a value or unit that
    does not fit.
    """
    row = _TABLE.get((kind, domain))
    if row is None or row.service is HouseService.SCRIPT_TURN_ON or kind is ActionKind.SET_LIGHT:
        return None
    fields = SERVICE_DATA[row.service]
    data: dict[str, JsonValue] = {}
    if row.reader is not None:
        datum = row.reader(value, unit)
        if datum is None or row.field not in fields:
            return None
        data[row.field] = datum
    return PlannedService(row.service, data) if _fits(fields, data) else None


def plan_look(look: LightLook, sent: Container[LookPart]) -> PlannedService | None:
    """Return `light.turn_on` with the parts of `look` that are `sent`. Never raises.

    The look is ALREADY clamped. EVERY part of it is held to its field, sent or not, so that a
    look is not let through by the light that could not take it. None means unsupported: a
    brightness outside 0..100, a colour temperature outside 1000..10000 kelvin. Home Assistant
    takes ONE colour per call, so where both are to be sent the colour goes and the white stays.
    """
    service = HouseService.LIGHT_TURN_ON
    fields = SERVICE_DATA[service]
    asked: dict[LookPart, JsonValue] = {}
    if look.brightness is not None:
        asked[LookPart.BRIGHTNESS] = finite_number(look.brightness)
    if look.color_temp is not None:
        kelvin = finite_number(look.color_temp)
        asked[LookPart.COLOR_TEMP] = None if kelvin is None else round(kelvin)
    if look.color is not None:
        asked[LookPart.COLOR] = look.color
    whole = {_LOOK_FIELDS[part]: datum for part, datum in asked.items()}
    if None in whole.values() or not set(whole) <= set(fields) or not _fits(fields, whole):
        return None
    sending = {part for part in asked if part in sent}
    if LookPart.COLOR in sending:
        sending.discard(LookPart.COLOR_TEMP)
    return PlannedService(service, {_LOOK_FIELDS[part]: asked[part] for part in sending})


def domains_of(kind: ActionKind) -> frozenset[str]:
    """Return the domains `kind` has a row for, which is all a DESCRIBED request can mean."""
    return frozenset(domain for (row_kind, domain) in _TABLE if row_kind is kind)


def routine_service() -> HouseService:
    """Return the service `run_routine` calls on a routine's script.

    This is the only way `script.turn_on` leaves this module.
    """
    return HouseService.SCRIPT_TURN_ON


def _fits(fields: Mapping[str, DataField], data: Mapping[str, JsonValue]) -> bool:
    for key, spec in fields.items():
        if key in data:
            if not spec.accepts(data[key]):
                return False
        elif spec.required:
            return False
    return True

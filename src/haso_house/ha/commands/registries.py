"""The registries, merged into `HouseRegistries` the way Home Assistant itself inherits.

Five kinds of reply feed one `Entity`, because no single one carries everything:

    entity registry list      entity id, platform, unique id, area, labels, device, disabled
    device registry list      the area and labels an entity inherits from its device
    area registry list        the rooms
    state dump                supported features, and the friendly name as a fallback
    extended registry entries aliases and device class, which the plain list leaves out

Where Home Assistant's data can be missing, the merge leaves the field empty rather than
guessing: an entity without a state has no supported features and, unless the registry knows one,
no device class, and the NEVER list treats "no device class" as the dangerous case.

Labels are the exception, because for them "empty" is the dangerous guess: a label is how the
owner says "never touch this" or "always ask for the button". Labels that cannot be read, or a
device that cannot be found, fail the whole merge, and the house stays unsynced.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from haso_house.domain.entities import Area, Entity, EntityRef, EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import HouseRegistries
from haso_house.domain.ids import AreaId, EntityId, LabelId, entity_domain
from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.ha.commands.errors import HaDecodeError
from haso_house.ha.commands.json_fields import (
    as_list,
    as_object,
    optional_text,
    required_texts,
    text,
    texts,
)
from haso_house.ha.commands.states import entity_id_of, states_from

FIRST_REPLIES = 4
"""Entity list, device list, area list, state dump: what arrives before the extended entries."""


@dataclass(frozen=True, slots=True)
class _Sources:
    """Everything an entity's registry row is merged with, keyed for look-up."""

    devices: Mapping[str, JsonObject]
    states: Mapping[EntityId, EntityState]
    extended: Mapping[str, JsonObject]


def enabled_entity_ids(entity_list: JsonValue) -> tuple[str, ...]:
    """Return the ids of the entities that are not disabled, in registry order.

    These are the ones whose extended entries are worth asking for.

    Raises:
        HaDecodeError: Not a list of registry entries.
    """
    rows = (as_object(row, "a registry entry") for row in as_list(entity_list, "the entity list"))
    return tuple(text(row, "entity_id") for row in rows if row.get("disabled_by") is None)


def merge(results: Sequence[JsonValue]) -> HouseRegistries:
    """Merge the four first replies and every extended-entries reply into `HouseRegistries`.

    Raises:
        HaDecodeError: A reply is missing or has the wrong shape.
    """
    if len(results) < FIRST_REPLIES:
        raise HaDecodeError("the registries need four replies before they can be merged")
    entity_rows, device_rows, area_rows, state_dump = results[:FIRST_REPLIES]
    sources = _Sources(
        devices={text(row, "id"): row for row in _objects(device_rows, "the device list")},
        states={state.entity_id: state for state in states_from(state_dump)},
        extended=_extended_entries(results[FIRST_REPLIES:]),
    )
    entities = (_entity(row, sources) for row in _objects(entity_rows, "the entity list"))
    areas = (
        Area(AreaId(text(row, "area_id")), text(row, "name"), texts(row, "aliases"))
        for row in _objects(area_rows, "the area list")
    )
    return HouseRegistries(tuple(e for e in entities if e is not None), tuple(areas))


def _objects(value: JsonValue, what: str) -> list[JsonObject]:
    return [as_object(row, f"a row of {what}") for row in as_list(value, what)]


def _extended_entries(replies: Sequence[JsonValue]) -> dict[str, JsonObject]:
    entries: dict[str, JsonObject] = {}
    for reply in replies:
        for entity_id, entry in as_object(reply, "the extended entries").items():
            if isinstance(entry, Mapping):  # null: the entity went away between the two reads
                entries[entity_id] = entry
    return entries


def _entity(row: JsonObject, sources: _Sources) -> Entity | None:
    """Merge one registry row; None for a disabled entity or one this project cannot name."""
    if row.get("disabled_by") is not None:
        return None
    try:
        entity_id = entity_id_of(row)
    except InvalidValueError:
        return None
    # An extended entry repeats its list row and adds to it. Laid over each other, a field is
    # found whichever of the two replies carries it in the Home Assistant version at hand.
    entry: JsonObject = {**row, **sources.extended.get(entity_id, {})}
    state = sources.states.get(entity_id)
    attributes: JsonObject = {} if state is None else state.attributes
    device_id = optional_text(entry, "device_id")
    device_area, device_labels = _inherited(device_id, sources.devices)
    area = optional_text(entry, "area_id") or device_area
    return Entity(
        entity_id=entity_id,
        ref=EntityRef(entity_domain(entity_id), text(entry, "platform"), _unique_id(entry)),
        name=_name(entry, attributes, entity_id),
        area_id=None if area is None else AreaId(area),
        labels=frozenset(
            LabelId(label) for label in required_texts(entry, "labels") + device_labels
        ),
        aliases=texts(entry, "aliases"),
        device_class=(
            optional_text(entry, "device_class")  # the owner's override ("Show as")
            or optional_text(entry, "original_device_class")  # what the integration says
            or optional_text(attributes, "device_class")  # what the live entity reports
        ),
        supported_features=_supported_features(attributes),
        device_id=device_id,
    )


def _inherited(
    device_id: str | None, devices: Mapping[str, JsonObject]
) -> tuple[str | None, tuple[str, ...]]:
    """Return the area and the labels an entity inherits from its device."""
    if device_id is None:
        return None, ()
    device = devices.get(device_id)
    if device is None:
        raise HaDecodeError("an entity names a device that the device list does not hold")
    return optional_text(device, "area_id"), required_texts(device, "labels")


def _unique_id(entry: JsonObject) -> str:
    # A few integrations register numbers; the registry keeps them, and a pin must still match.
    value = entry.get("unique_id")
    if isinstance(value, str | int) and not isinstance(value, bool):
        return str(value)
    raise HaDecodeError("the field 'unique_id' is missing or is neither text nor a number")


def _name(entry: JsonObject, attributes: JsonObject, entity_id: EntityId) -> str:
    return (
        optional_text(entry, "name")  # the owner's own name for it
        or optional_text(attributes, "friendly_name")
        or optional_text(entry, "original_name")
        or entity_id
    )


def _supported_features(attributes: JsonObject) -> int:
    value = attributes.get("supported_features")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0

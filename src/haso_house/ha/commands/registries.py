"""The registries, merged into `HouseRegistries` the way Home Assistant itself inherits.

A missing field stays empty rather than guessed, except where an empty one would drop the owner's
"never touch this". Labels that cannot be read fail the whole merge. An entity without an identity
to pin it by, or with a device that is not in the list, is left out whole, and named as such.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from haso_house.domain import (
    Area,
    AreaId,
    Entity,
    EntityId,
    EntityRef,
    EntityState,
    HouseRegistries,
    InvalidValueError,
    JsonObject,
    JsonValue,
    LabelId,
    entity_domain,
    folded,
    singular_key,
)
from haso_house.ha.commands.json_fields import (
    HaDecodeError,
    as_list,
    as_object,
    entity_id_of,
    optional_text,
    required_texts,
    states_from,
    text,
    texts,
)

FIRST_REPLIES = 4
"""Entity list, device list, area list, state dump: what arrives before the extended entries."""

_SHOW_AS = "switch_as_x"
"""Home Assistant's platform, and option, behind a switch's "Show as light" (cover, fan, ...)."""


class _UnreadableEntityError(HaDecodeError):
    """What THIS entity is, or which labels it inherits, cannot be told; the others can stand."""


@dataclass(frozen=True, slots=True)
class _Sources:
    """Everything an entity's registry row is merged with, keyed for look-up."""

    devices: Mapping[str, JsonObject]
    states: Mapping[EntityId, EntityState]
    extended: Mapping[str, JsonObject]
    rows: Mapping[str, JsonObject]


def enabled_entity_ids(entity_list: JsonValue) -> tuple[str, ...]:
    """Return the ids of the entities that are not disabled, in registry order.

    Raises:
        HaDecodeError: Not a list of registry entries.
    """
    rows = (as_object(row, "a registry entry") for row in as_list(entity_list, "the entity list"))
    return tuple(text(row, "entity_id") for row in rows if row.get("disabled_by") is None)


def merge(results: Sequence[JsonValue]) -> HouseRegistries:
    """Merge the four first replies and every extended-entries reply into `HouseRegistries`.

    Raises:
        HaDecodeError: A reply is missing or has the wrong shape. One entity without a readable
            `unique_id` or device does not raise: it is left out, and stands in `unreadable`.
    """
    if len(results) < FIRST_REPLIES:
        raise HaDecodeError("the registries need four replies before they can be merged")
    entity_list, device_rows, area_rows, state_dump = results[:FIRST_REPLIES]
    entity_rows = _objects(entity_list, "the entity list")
    sources = _Sources(
        devices={text(row, "id"): row for row in _objects(device_rows, "the device list")},
        states={state.entity_id: state for state in states_from(state_dump)},
        extended=_extended_entries(results[FIRST_REPLIES:]),
        rows={text(row, "entity_id"): row for row in entity_rows},
    )
    entities: list[Entity] = []
    unreadable: set[EntityId] = set()
    for row in entity_rows:
        try:
            entity = _entity(row, sources)
        except _UnreadableEntityError:
            unreadable.add(EntityId(text(row, "entity_id")))
            continue
        if entity is not None:
            entities.append(entity)
    areas = (
        Area(
            AreaId(text(row, "area_id")),
            text(row, "name"),
            texts(row, "aliases"),
            frozenset(LabelId(label) for label in texts(row, "labels")),
        )
        for row in _objects(area_rows, "the area list")
    )
    return HouseRegistries(tuple(entities), tuple(areas), frozenset(unreadable))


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
    """Merge one registry row; None for a disabled entity or one this project cannot name.

    Raises:
        _UnreadableEntityError: It, or the switch it shows, has no readable identity or device.
    """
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
    device_area, device_labels, parent_id = _inherited(device_id, sources.devices)
    area = optional_text(entry, "area_id") or device_area
    labels = required_texts(entry, "labels") + device_labels
    shows = _shown(entry, sources)
    name = _name(entry, attributes, entity_id)
    return Entity(
        entity_id=entity_id,
        ref=EntityRef(entity_domain(entity_id), text(entry, "platform"), _unique_id(entry)),
        name=name,
        area_id=None if area is None else AreaId(area),
        labels=frozenset(LabelId(label) for label in labels)
        | (frozenset[LabelId]() if shows is None else shows.labels),
        aliases=_aliases(entry, name, entity_domain(entity_id)),
        device_class=(
            optional_text(entry, "device_class")  # the owner's override ("Show as")
            or optional_text(entry, "original_device_class")  # what the integration says
            or optional_text(attributes, "device_class")  # what the live entity reports
        ),
        supported_features=_supported_features(attributes),
        device_id=device_id,
        # Only what the owner hid. Home Assistant hides a light group's members, and the switch
        # behind a "show as" light, and people still say those names.
        hidden=entry.get("hidden_by") == "user",
        entity_category=optional_text(entry, "entity_category"),
        parent_device_id=parent_id,
        shows=shows,
    )


def _inherited(
    device_id: str | None, devices: Mapping[str, JsonObject]
) -> tuple[str | None, tuple[str, ...], str | None]:
    """Return the area and the labels an entity inherits from its device, and that one's parent.

    A CHILD device (one channel of a relay) stands in its parent's area when it has none, and has
    its parent's labels as well: Home Assistant takes a label on a device to mean its children too.
    A child is never the parent of another.
    """
    if device_id is None:
        return None, (), None
    device = _device(device_id, devices)
    area, labels = optional_text(device, "area_id"), required_texts(device, "labels")
    parent_id = optional_text(device, "parent_device_id")
    if parent_id is None:
        return area, labels, None
    parent = _device(parent_id, devices)
    labels += required_texts(parent, "labels")
    return area or optional_text(parent, "area_id"), labels, parent_id


def _shown(entry: JsonObject, sources: _Sources) -> Entity | None:
    """Return the switch that this entity shows as a light (cover, fan); None for any other entity.

    Whoever switches the light switches that switch, and Home Assistant copies no label to it.
    """
    options = entry.get("options") if entry.get("platform") == _SHOW_AS else None
    shown = options.get(_SHOW_AS) if isinstance(options, Mapping) else None
    switch_id = shown.get("entity_id") if isinstance(shown, Mapping) else None
    switch = sources.rows.get(switch_id) if isinstance(switch_id, str) else None
    # None: it was removed, and the light switches nothing. What shows a switch is never one.
    return (
        None if switch is None or switch.get("platform") == _SHOW_AS else _entity(switch, sources)
    )


def _device(device_id: str, devices: Mapping[str, JsonObject]) -> JsonObject:
    device = devices.get(device_id)
    if device is None:
        raise _UnreadableEntityError("an entity names a device that the device list does not hold")
    return device


def _unique_id(entry: JsonObject) -> str:
    # A few integrations register numbers; the registry keeps them, and a pin must still match.
    value = entry.get("unique_id")
    if isinstance(value, str | int) and not isinstance(value, bool):
        return str(value)
    raise _UnreadableEntityError("the field 'unique_id' is neither text nor a number")


def _name(entry: JsonObject, attributes: JsonObject, entity_id: EntityId) -> str:
    # The state's first: it is the whole name, as people see it. Since Home Assistant 2026.12 the
    # registry keeps the owner's own name without the device's in front ("Light", of two lamps).
    return (
        optional_text(attributes, "friendly_name")
        or optional_text(entry, "name")
        or optional_text(entry, "original_name")
        or entity_id
    )


def _aliases(entry: JsonObject, name: str, domain: str) -> tuple[str, ...]:
    """The owner's aliases, and the name he typed where people are shown a longer one.

    "Floor Lamp" on the device "Bulb 3" is shown as "Bulb 3 Floor Lamp", and he says "floor lamp".
    A name that only tells WHAT the thing is ("Light") is left out: said in a room it means every
    light there, and would pick out this one.
    """
    aliases, typed = texts(entry, "aliases"), folded(optional_text(entry, "name") or "")
    known = {"", domain.replace("_", " "), *(folded(each) for each in (name, *aliases))}
    return aliases if {typed, singular_key(typed)} & known else (*aliases, text(entry, "name"))


def _supported_features(attributes: JsonObject) -> int:
    value = attributes.get("supported_features")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0

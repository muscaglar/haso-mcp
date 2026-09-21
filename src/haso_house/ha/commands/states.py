"""Reading a state as Home Assistant writes it in full: in the state dump and inside events."""

from __future__ import annotations

from collections.abc import Mapping

from haso_house.domain.entities import EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId, parse_entity_id
from haso_house.domain.json_types import EMPTY_OBJECT, JsonObject, JsonValue, frozen_object
from haso_house.ha.commands.json_fields import as_list, as_object, text, utc_from_iso


def entity_id_of(source: JsonObject) -> EntityId:
    """Return the entity id a state, an event or a registry entry carries under `entity_id`.

    Raises:
        HaDecodeError: The field is absent.
        InvalidValueError: It is not an id this project can name (see `parse_entity_id`).
    """
    return parse_entity_id(text(source, "entity_id"))


def state_from(value: JsonValue) -> EntityState:
    """Turn one full state object into an `EntityState`. Attributes are kept unfiltered.

    Raises:
        HaDecodeError: Not an object, or a field is missing or mistyped.
        InvalidValueError: The state belongs to an entity id this project cannot name.
    """
    source = as_object(value, "a state")
    attributes = source.get("attributes")
    return EntityState(
        entity_id=entity_id_of(source),
        state=text(source, "state"),
        last_changed=utc_from_iso(text(source, "last_changed"), "last_changed"),
        last_updated=utc_from_iso(text(source, "last_updated"), "last_updated"),
        attributes=frozen_object(attributes) if isinstance(attributes, Mapping) else EMPTY_OBJECT,
    )


def states_from(value: JsonValue) -> tuple[EntityState, ...]:
    """Turn the state dump into states.

    A state whose entity id this project cannot name is left out: such an entity can never be
    acted on, and one odd row must not take the whole house offline. A row of the wrong SHAPE
    is different: it means the format changed, and that must be loud.

    Raises:
        HaDecodeError: Not a list, or a row of the wrong shape.
    """
    states: list[EntityState] = []
    for row in as_list(value, "the state dump"):
        try:
            states.append(state_from(row))
        except InvalidValueError:
            continue
    return tuple(states)

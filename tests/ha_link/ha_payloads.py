"""Home Assistant-shaped JSON for the tests of the link: states, registry rows, events.

These are the shapes the codec is written against. They come from knowledge of Home Assistant's
WebSocket API, not from a recording; see the package's notes on recording real fixtures.
"""

from __future__ import annotations

from typing import Any

ELM_TIME = "2026-03-02T08:00:00+00:00"

type Json = dict[str, Any]


def state_json(
    entity_id: str,
    state: str = "on",
    *,
    changed: str = ELM_TIME,
    updated: str | None = None,
    **attributes: Any,
) -> Json:
    """One state as the state dump and state_changed events carry it."""
    return {
        "entity_id": entity_id,
        "state": state,
        "attributes": attributes,
        "last_changed": changed,
        "last_updated": updated or changed,
        "context": {"id": "01HZX", "parent_id": None, "user_id": None},
    }


def entity_row(
    entity_id: str, *, platform: str = "hue", unique_id: str | int | None = None, **fields: Any
) -> Json:
    """One row of the entity registry LIST: no aliases, no device class."""
    row: Json = {
        "entity_id": entity_id,
        "platform": platform,
        "unique_id": unique_id if unique_id is not None else f"elm-{entity_id.split('.')[1]}",
        "area_id": None,
        "device_id": None,
        "labels": [],
        "name": None,
        "original_name": None,
        "disabled_by": None,
        "hidden_by": None,
    }
    return {**row, **fields}


def device_row(
    device_id: str, *, area_id: str | None = None, labels: list[str] | None = None
) -> Json:
    """One row of the device registry list."""
    return {"id": device_id, "area_id": area_id, "labels": labels or [], "name": "A device"}


def area_row(area_id: str, name: str, aliases: list[str] | None = None) -> Json:
    """One row of the area registry list."""
    return {"area_id": area_id, "name": name, "aliases": aliases or [], "floor_id": None}


def extended_entry(entity_id: str, **fields: Any) -> Json:
    """One EXTENDED registry entry: what the list leaves out."""
    entry: Json = {
        "entity_id": entity_id,
        "aliases": [],
        "device_class": None,
        "original_device_class": None,
        "capabilities": None,
    }
    return {**entry, **fields}


def state_changed_data(entity_id: str, old: str | None, new: str | None) -> Json:
    """The data of a state_changed event; None means the entity appeared or was removed."""
    return {
        "entity_id": entity_id,
        "old_state": None if old is None else state_json(entity_id, old),
        "new_state": None if new is None else state_json(entity_id, new),
    }

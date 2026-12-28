"""The documented calls of every tool, the parser that reads each, and generators of bad variants.

Shared by the argument tests. The examples are the shapes of docs/CONTRACTS.md section 3 with
every optional field present, at Elm Cottage. A tool with two shapes (`policy_explain` takes an
action OR an utterance; `act` takes a `value` OR, with `set_light`, a `light`) has a call for
each, so that every published property is swept.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator, Mapping
from typing import Any, cast

from haso_house.domain import EntryPoint
from haso_mcp import arguments
from haso_mcp.schemas import TOOL_SCHEMAS

MARKER = "zzMARKERzz"
"""A value no message of this project contains: if it shows up, a client's value was echoed."""

type Arguments = dict[str, Any]
type Parser = Callable[[Mapping[str, object]], object]

PARSERS: Mapping[EntryPoint, Parser] = {
    EntryPoint.HANDLE_UTTERANCE: arguments.parse_handle_utterance,
    EntryPoint.ACT: arguments.parse_act,
    EntryPoint.RUN_ROUTINE: arguments.parse_run_routine,
    EntryPoint.UNDO: arguments.parse_undo,
    EntryPoint.RUN_SCENE: arguments.parse_run_scene,
    EntryPoint.SAVE_SCENE: arguments.parse_save_scene,
    EntryPoint.FIND: arguments.parse_find,
    EntryPoint.QUERY: arguments.parse_query,
    EntryPoint.WEATHER: arguments.parse_weather,
    EntryPoint.LOCATION: arguments.parse_location,
    EntryPoint.NODE_HELLO: arguments.parse_node_hello,
    EntryPoint.OUTBOX_ACK: arguments.parse_outbox_ack,
    EntryPoint.REGISTRY_LIST: arguments.parse_registry_list,
    EntryPoint.ENTITY_GET: arguments.parse_entity_get,
    EntryPoint.HISTORY: arguments.parse_history,
    EntryPoint.LOGBOOK: arguments.parse_history,
    EntryPoint.SYSTEM_LOG: arguments.parse_tail,
    EntryPoint.AUDIT_TAIL: arguments.parse_tail,
    EntryPoint.POLICY_EXPLAIN: arguments.parse_policy_explain,
    EntryPoint.AGENDA: arguments.parse_agenda,
    EntryPoint.NOTES_SEARCH: arguments.parse_notes_search,
    EntryPoint.NOTES_READ: arguments.parse_notes_read,
    EntryPoint.NOTES_APPEND: arguments.parse_notes_append,
    EntryPoint.TODO_LIST: arguments.parse_todo_list,
    EntryPoint.TODO_ADD: arguments.parse_todo_item,
    EntryPoint.TODO_DONE: arguments.parse_todo_item,
    EntryPoint.SEND_TO_PHONE: arguments.parse_send_to_phone,
    EntryPoint.SAY_IN_ROOM: arguments.parse_say_in_room,
}

_DIM_THE_KITCHEN: Arguments = {
    "action": "set_brightness",
    "targets": {
        "entity_ids": ["light.kitchen_ceiling", "light.kitchen_counter"],
        "area": "kitchen",
        "domain": "light",
        "name": "ceiling",
    },
    "value": 40,
    "unit": "%",
}

DOCUMENTED: Mapping[EntryPoint, Arguments] = {
    EntryPoint.HANDLE_UTTERANCE: {
        "text": "turn on the kitchen lights",
        "language": "en-GB",
        "idempotency_key": "turn-7",
        "dry_run": True,
    },
    EntryPoint.ACT: {**_DIM_THE_KITCHEN, "idempotency_key": "turn-7", "dry_run": True},
    EntryPoint.RUN_ROUTINE: {
        "routine": "fountain_off",
        "for_minutes": 360,
        "idempotency_key": "turn-8",
        "dry_run": True,
    },
    EntryPoint.UNDO: {"idempotency_key": "turn-9"},
    EntryPoint.RUN_SCENE: {"scene": "date night", "idempotency_key": "turn-11", "dry_run": True},
    EntryPoint.SAVE_SCENE: {"name": "date night", "area": "lounge"},
    EntryPoint.FIND: {"query": "ceiling", "area": "kitchen", "domain": "light", "limit": 3},
    EntryPoint.QUERY: {
        "kind": "how_long_on",
        "entity_ids": ["light.kitchen_ceiling"],
        "area": "kitchen",
        "domain": "light",
        "state": "on",
        "period_hours": 48,
    },
    EntryPoint.WEATHER: {"when": "tomorrow"},
    EntryPoint.LOCATION: {},
    EntryPoint.NODE_HELLO: {
        "manifest": {"name": "voice-node", "version": "0.1.0", "contract_min": 1, "contract_max": 1}
    },
    EntryPoint.OUTBOX_ACK: {"id": "item-1", "result": "spoken", "answer": "yes please"},
    EntryPoint.REGISTRY_LIST: {
        "kind": "entities",
        "area": "kitchen",
        "domain": "light",
        "limit": 20,
    },
    EntryPoint.ENTITY_GET: {"entity_id": "cover.lounge_blind"},
    EntryPoint.HISTORY: {"entity_ids": ["light.kitchen_ceiling"], "period_hours": 12},
    EntryPoint.LOGBOOK: {"entity_ids": ["switch.server_rack"], "period_hours": 12},
    EntryPoint.SYSTEM_LOG: {"limit": 10},
    EntryPoint.AUDIT_TAIL: {"limit": 10},
    EntryPoint.POLICY_EXPLAIN: {
        "client": "kitchen-node",
        "language": "en-GB",
        "action": _DIM_THE_KITCHEN,
    },
    EntryPoint.AGENDA: {"range": "tomorrow"},
    EntryPoint.NOTES_SEARCH: {"query": "boiler service", "limit": 3},
    EntryPoint.NOTES_READ: {"note_id": "house/boiler.md"},
    EntryPoint.NOTES_APPEND: {"text": "buy oat milk"},
    EntryPoint.TODO_LIST: {"list": "shopping"},
    EntryPoint.TODO_ADD: {"item": "oat milk", "also": ["eggs", "tea"], "list": "shopping"},
    EntryPoint.TODO_DONE: {"item": "oat milk", "also": ["eggs"], "list": "shopping"},
    EntryPoint.SEND_TO_PHONE: {
        "person": "alice",
        "text": "Dinner is at seven.",
        "title": "Supper",
        "destination": "Old Mill, Elm Lane",
        "mode": "walking",
    },
    EntryPoint.SAY_IN_ROOM: {"room": "Snug", "text": "Dinner is ready."},
}


EXPLAIN_AN_UTTERANCE: Arguments = {
    "client": "kitchen-node",
    "utterance": "open the lounge blind",
    "language": "en-GB",
}
"""The other documented shape of `policy_explain`."""

_LIGHT_THE_LOUNGE: Arguments = {
    "action": "set_light",
    "targets": {"area": "lounge", "domain": "light"},
    "light": {"brightness": 30, "color_temp": "warm", "color": "darkorange"},
}

SET_A_LOOK: Arguments = {**_LIGHT_THE_LOUNGE, "idempotency_key": "turn-10", "dry_run": True}
"""The other documented shape of `act`: a look, with every part of it."""

EXPLAIN_A_LOOK: Arguments = {"client": "lounge-node", "action": _LIGHT_THE_LOUNGE}
"""`policy_explain` of a look, so that its parts are swept inside an action too."""

CALLS: tuple[tuple[str, EntryPoint, Arguments], ...] = (
    *((tool.value, tool, call) for tool, call in DOCUMENTED.items()),
    ("policy_explain-utterance", EntryPoint.POLICY_EXPLAIN, EXPLAIN_AN_UTTERANCE),
    ("act-set_light", EntryPoint.ACT, SET_A_LOOK),
    ("policy_explain-set_light", EntryPoint.POLICY_EXPLAIN, EXPLAIN_A_LOOK),
)
"""Every documented call as (label, tool, arguments): what the sweeps run over."""


def documented(tool: EntryPoint, **changes: object) -> Arguments:
    """A deep copy of the tool's documented call, with top-level fields replaced."""
    return {**copy.deepcopy(DOCUMENTED[tool]), **changes}


def without(tool: EntryPoint, *keys: str) -> Arguments:
    """The tool's documented call with some top-level fields left out."""
    return {key: value for key, value in documented(tool).items() if key not in keys}


_WRONG: tuple[object, ...] = (
    None,
    True,
    0,
    -1,
    10**6,
    10**400,
    1.5,
    2.0,
    float("nan"),
    float("inf"),
    "",
    MARKER,
    MARKER * 60,
    f"light.{MARKER}",
    [MARKER],
    [f"person.{MARKER.lower()}"],
    {MARKER: MARKER},
    [],
    {},
)


def broken_variants(example: Arguments) -> Iterator[tuple[str, Arguments]]:
    """Every documented call with ONE thing wrong: a field gone, replaced, or a key too many.

    Yields a label and the arguments. Every replacement value that is text carries `MARKER`.
    """
    for path in _paths(example):
        label = ".".join(str(step) for step in path)
        gone = copy.deepcopy(example)
        _delete(gone, path)
        yield f"{label} removed", gone
        for number, wrong in enumerate(_WRONG):
            changed = copy.deepcopy(example)
            _replace(changed, path, copy.deepcopy(wrong))
            yield f"{label} replaced #{number}", changed
    for path in [(), *_paths(example)]:
        extra = copy.deepcopy(example)
        node = _at(extra, path)
        if isinstance(node, dict):
            node[MARKER] = MARKER
            yield (
                f"{'.'.join(str(step) for step in path) or 'arguments'} plus an unknown key",
                extra,
            )


def half_character_variants(example: Arguments) -> Iterator[tuple[str, Arguments]]:
    """The call with half of a Unicode character at the end of ONE of its texts, at any depth.

    JSON can write one ("\\ud800"), and Python reads it; no text that is sent on may hold it.
    """
    for path in _paths(example):
        text = _at(example, path)
        if isinstance(text, str):
            for half in ("\ud800", "\udfff"):
                broken = copy.deepcopy(example)
                _replace(broken, path, text + half)
                yield ".".join(str(step) for step in path), broken


def _paths(node: object, prefix: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    children: list[tuple[object, object]] = []
    if isinstance(node, dict):
        children = list(cast("dict[object, object]", node).items())
    elif isinstance(node, list):
        children = list(enumerate(cast("list[object]", node)))
    found: list[tuple[object, ...]] = []
    for step, child in children:
        found.append((*prefix, step))
        found.extend(_paths(child, (*prefix, step)))
    return found


def _at(root: Any, path: tuple[object, ...]) -> Any:
    for step in path:
        root = root[step]
    return root


def _replace(root: Any, path: tuple[object, ...], value: object) -> None:
    _at(root, path[:-1])[path[-1]] = value


def _delete(root: Any, path: tuple[object, ...]) -> None:
    del _at(root, path[:-1])[path[-1]]


_PLAUSIBLE: tuple[object, ...] = ("lounge", 3, True, ["light.kitchen_ceiling"], {"area": "lounge"})
"""Values a smuggled field might carry: one of them fits whatever type a lax parser expects."""


def published_property_names() -> frozenset[str]:
    """Every property name any tool publishes, at any depth."""

    def names(schema: object) -> Iterator[str]:
        if isinstance(schema, Mapping):
            node = cast("Mapping[str, object]", schema)
            properties = cast("Mapping[str, object]", node.get("properties", {}))
            yield from properties
            for child in properties.values():
                yield from names(child)

    return frozenset(name for schema in TOOL_SCHEMAS.values() for name in names(schema))


def smuggled_variants(tool: EntryPoint, example: Arguments) -> Iterator[tuple[str, Arguments]]:
    """The call plus ONE field that some tool publishes, but not this object of this tool.

    An unknown key that looks like nonsense is one thing. `area` on `run_routine` is another:
    it is the key a well-meaning change would add to a parser's allow-list.
    """
    known = published_property_names()
    for path in [(), *_paths(example)]:
        if not isinstance(_at(example, path), dict):
            continue
        schema: Any = TOOL_SCHEMAS[tool]
        for step in path:
            schema = schema["properties"][step]
        for name in sorted(known - set(schema["properties"])):
            for value in _PLAUSIBLE:
                smuggled = copy.deepcopy(example)
                _at(smuggled, path)[name] = copy.deepcopy(value)
                where = ".".join(str(step) for step in path) or "arguments"
                yield f"{where} plus `{name}` = {value!r}", smuggled

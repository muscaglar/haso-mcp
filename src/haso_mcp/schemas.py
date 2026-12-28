"""Every tool's published JSON input schema; its description is in `haso_mcp.descriptions`.

docs/CONTRACTS.md section 3 is the specification and a test compares the two; the SDK does not
validate against these schemas, `haso_mcp.arguments` does.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from types import MappingProxyType

from haso_house.domain import (
    DEFAULT_LANGUAGE,
    DEFAULT_PERIOD_HOURS,
    DEFAULT_ROWS,
    HARD_WITNESS_MAX_ENTITIES,
    MAX_ACK_ANSWER_LENGTH,
    MAX_CONTRACT_NUMBER,
    MAX_FIND_LIMIT,
    MAX_HISTORY_ENTITIES,
    MAX_HISTORY_HOURS,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    MAX_LISTING_LIMIT,
    MAX_NODE_NAME_LENGTH,
    MAX_NOTE_APPEND_LENGTH,
    MAX_NOTE_HITS,
    MAX_NOTE_ID_LENGTH,
    MAX_NOTE_QUERY_LENGTH,
    MAX_PERIOD_HOURS,
    MAX_QUERY_ENTITIES,
    MAX_ROOM_NAME_LENGTH,
    MAX_ROUTINE_MINUTES,
    MAX_SCENE_NAME_LENGTH,
    MAX_SPOKEN_TEXT_LENGTH,
    MAX_TAIL_LIMIT,
    MAX_TODO_ITEM_LENGTH,
    MAX_TODO_LIST_NAME_LENGTH,
    MAX_UTTERANCE_LENGTH,
    PHONE_TEXT_LENGTHS,
    AckResult,
    ActionKind,
    AgendaRange,
    EntryPoint,
    JsonObject,
    JsonValue,
    ListingKind,
    QueryKind,
    TodoItemRequest,
    TravelMode,
    WeatherWhen,
    frozen_object,
)
from haso_mcp.argument_fields import MAX_LANGUAGE_LENGTH

_ENTITY_ID_PATTERN = r"^[a-z0-9_]+\.[a-z0-9_]+$"
_AREA_MEANING = (
    'an area name, alias or id; "*" means the whole house; absent means the caller\'s own room'
)
_DOMAIN_MEANING = (
    "the kind of thing: light, scene, climate, media_player, cover or vacuum; "
    "give it whenever you can"
)
_NAME_MEANING = (
    "an entity's name or alias, in any case; when none is named exactly so, "
    "its English plural or singular matches too"
)
_LIGHT_MEANING = (
    "how the lights should look, with set_light only, which needs it; each light takes what it "
    "can, and the answer says what one could not"
)
_COLOR_TEMP_MEANING = (
    "a white, in kelvin (2700 is warm, 6500 cool), or the word warm, neutral or cool; given "
    "with color, it is what a light that cannot show the colour takes instead"
)
_COLOR_MEANING = "a colour: a CSS colour name such as red, orange or deepskyblue, or #rrggbb"
_SCENE_MEANING = "the name of a scene, as listed at the end of this tool's description"
_SCENE_NAME_MEANING = "what the person called the scene, in a few plain words"
_SCENE_AREA_MEANING = "an area name, alias or id; absent means the caller's own room"
_PERSON_MEANING = (
    "who gets the note: one of the people listed at the end of this tool's description"
)
_PHONE_TEXT_MEANING = "the note itself, one short paragraph in the person's own words"
_PHONE_TITLE_MEANING = "a short heading; without one, a destination is the heading"
_DESTINATION_MEANING = (
    "a place, as the person said it; the note then opens directions to it, from wherever the "
    "phone is"
)
_MODE_MEANING = "how they mean to get there; only with destination"


def _closed(
    properties: Mapping[str, JsonValue], *required: str, **keywords: JsonValue
) -> dict[str, JsonValue]:
    """An object that accepts the listed properties and nothing else."""
    schema: dict[str, JsonValue] = {"type": "object"}
    if required:
        schema["required"] = list(required)
    return {**schema, "additionalProperties": False, **keywords, "properties": properties}


def _integer(minimum: int, maximum: int, default: int) -> dict[str, JsonValue]:
    return {"type": "integer", "minimum": minimum, "maximum": maximum, "default": default}


def _words(most: int) -> dict[str, JsonValue]:
    return {"type": "string", "minLength": 1, "maxLength": most}


def _entity_ids(most: int, **keywords: JsonValue) -> dict[str, JsonValue]:
    items: dict[str, JsonValue] = {"type": "string", "pattern": _ENTITY_ID_PATTERN}
    return {"type": "array", **keywords, "maxItems": most, "items": items}


_FOR_MINUTES: JsonObject = {
    "type": "integer",
    "minimum": 1,
    "maximum": MAX_ROUTINE_MINUTES,
    "description": (
        "How long, in MINUTES (6 hours is 360), only for a routine marked [.. min] "
        "and only when a length was said."
    ),
}
_TEXT: JsonObject = {"type": "string"}
_KEY: JsonObject = {"type": "string", "minLength": 1, "maxLength": MAX_IDEMPOTENCY_KEY_LENGTH}
_UTTERANCE: JsonObject = {"type": "string", "minLength": 1, "maxLength": MAX_UTTERANCE_LENGTH}
_LANGUAGE: JsonObject = {
    "type": "string",
    "maxLength": MAX_LANGUAGE_LENGTH,
    "default": DEFAULT_LANGUAGE,
}
_DRY_RUN: JsonObject = {
    "type": "boolean",
    "default": False,
    "description": "answer what WOULD happen and run nothing; set by the harness, never by a model",
}
_NODE_WORD: JsonObject = {"type": "string", "maxLength": MAX_NODE_NAME_LENGTH}
_CONTRACT: JsonObject = {"type": "integer", "minimum": 1, "maximum": MAX_CONTRACT_NUMBER}
_PERIOD = _integer(1, MAX_PERIOD_HOURS, DEFAULT_PERIOD_HOURS)
_HISTORY_PERIOD = _integer(1, MAX_HISTORY_HOURS, DEFAULT_PERIOD_HOURS)

_TARGETS = _closed(
    {
        "entity_ids": _entity_ids(HARD_WITNESS_MAX_ENTITIES),
        "area": {"type": "string", "description": _AREA_MEANING},
        "domain": {"type": "string", "description": _DOMAIN_MEANING},
        "name": {"type": "string", "description": _NAME_MEANING},
    },
    minProperties=1,
)
_LIGHT = _closed(
    {
        "brightness": {"type": "number", "description": "percent, 0 to 100"},
        "color_temp": {"type": ["number", "string"], "description": _COLOR_TEMP_MEANING},
        "color": {"type": "string", "description": _COLOR_MEANING},
    },
    minProperties=1,
    description=_LIGHT_MEANING,
)
_ACTION: Mapping[str, JsonValue] = {
    "action": {"enum": [kind.value for kind in ActionKind]},
    "targets": _TARGETS,
    "value": {"type": ["number", "string"]},
    "unit": _TEXT,
    "light": _LIGHT,
}
_HISTORY = _closed(
    {"entity_ids": _entity_ids(MAX_HISTORY_ENTITIES, minItems=1), "period_hours": _HISTORY_PERIOD},
    "entity_ids",
)
_TAIL = _closed({"limit": _integer(1, MAX_TAIL_LIMIT, DEFAULT_ROWS)})
_TODO_LIST: JsonObject = {
    **_words(MAX_TODO_LIST_NAME_LENGTH),
    "description": "the household's own name for one of its lists; absent means the default list",
}
_TODO_ALSO: JsonObject = {
    "type": "array",
    "items": _words(MAX_TODO_ITEM_LENGTH),
    "maxItems": TodoItemRequest.MOST_AT_ONCE - 1,
    "description": "everything else the person named in the same breath, one entry each",
}
_TODO_ITEM = _closed(
    {"item": _words(MAX_TODO_ITEM_LENGTH), "also": _TODO_ALSO, "list": _TODO_LIST}, "item"
)
_E = EntryPoint

_SCHEMAS: Mapping[EntryPoint, JsonObject] = {
    _E.HANDLE_UTTERANCE: _closed(
        {"text": _UTTERANCE, "language": _LANGUAGE, "idempotency_key": _KEY, "dry_run": _DRY_RUN},
        "text",
        "idempotency_key",
    ),
    _E.ACT: _closed(
        {**_ACTION, "idempotency_key": _KEY, "dry_run": _DRY_RUN},
        "action",
        "targets",
        "idempotency_key",
    ),
    _E.RUN_ROUTINE: _closed(
        {
            "routine": {"type": "string", "description": "a routine id declared in policy.yaml"},
            "for_minutes": _FOR_MINUTES,
            "idempotency_key": _KEY,
            "dry_run": _DRY_RUN,
        },
        "routine",
        "idempotency_key",
    ),
    _E.UNDO: _closed({"idempotency_key": _KEY}, "idempotency_key"),
    _E.RUN_SCENE: _closed(
        {
            "scene": {**_words(MAX_SCENE_NAME_LENGTH), "description": _SCENE_MEANING},
            "idempotency_key": _KEY,
            "dry_run": _DRY_RUN,
        },
        "scene",
        "idempotency_key",
    ),
    _E.SAVE_SCENE: _closed(
        {
            "name": {**_words(MAX_SCENE_NAME_LENGTH), "description": _SCENE_NAME_MEANING},
            "area": {"type": "string", "description": _SCENE_AREA_MEANING},
        },
        "name",
    ),
    _E.FIND: _closed(
        {
            "query": _TEXT,
            "area": _TEXT,
            "domain": _TEXT,
            "limit": _integer(1, MAX_FIND_LIMIT, MAX_FIND_LIMIT),
        }
    ),
    _E.QUERY: _closed(
        {
            "kind": {"enum": [kind.value for kind in QueryKind]},
            "entity_ids": {"type": "array", "maxItems": MAX_QUERY_ENTITIES, "items": _TEXT},
            "area": _TEXT,
            "domain": _TEXT,
            "state": _TEXT,
            "period_hours": _PERIOD,
        },
        "kind",
    ),
    _E.WEATHER: _closed(
        {
            "when": {
                "enum": [when.value for when in WeatherWhen],
                "description": (
                    "now: the current weather only; today: hour by hour for the rest of the day; "
                    "tomorrow: that day; week: today and the following days, day by day: the one "
                    "to ask for a weekend or any day after tomorrow. One call is enough"
                ),
            }
        },
        "when",
    ),
    _E.LOCATION: _closed({}),
    _E.NODE_HELLO: _closed(
        {
            "manifest": _closed(
                {
                    "name": _NODE_WORD,
                    "version": _NODE_WORD,
                    "contract_min": _CONTRACT,
                    "contract_max": _CONTRACT,
                },
                "name",
                "version",
                "contract_min",
                "contract_max",
            )
        },
        "manifest",
    ),
    _E.OUTBOX_ACK: _closed(
        {
            "id": _TEXT,
            "result": {"enum": [result.value for result in AckResult]},
            "answer": {"type": "string", "maxLength": MAX_ACK_ANSWER_LENGTH},
        },
        "id",
        "result",
    ),
    _E.REGISTRY_LIST: _closed(
        {
            "kind": {"enum": [kind.value for kind in ListingKind]},
            "area": _TEXT,
            "domain": _TEXT,
            "limit": _integer(1, MAX_LISTING_LIMIT, DEFAULT_ROWS),
        },
        "kind",
    ),
    _E.ENTITY_GET: _closed(
        {"entity_id": {"type": "string", "pattern": _ENTITY_ID_PATTERN}}, "entity_id"
    ),
    _E.HISTORY: _HISTORY,
    _E.LOGBOOK: _HISTORY,
    _E.SYSTEM_LOG: _TAIL,
    _E.AUDIT_TAIL: _TAIL,
    _E.POLICY_EXPLAIN: _closed(
        {
            "client": {"type": "string", "description": "the id of the client to evaluate as"},
            "utterance": _UTTERANCE,
            "language": _LANGUAGE,
            "action": _closed(_ACTION, "action", "targets"),
        },
        "client",
        oneOf=[{"required": ["utterance"]}, {"required": ["action"]}],
    ),
    _E.AGENDA: _closed({"range": {"enum": [span.value for span in AgendaRange]}}, "range"),
    _E.NOTES_SEARCH: _closed(
        {
            "query": _words(MAX_NOTE_QUERY_LENGTH),
            "limit": _integer(1, MAX_NOTE_HITS, MAX_NOTE_HITS),
        },
        "query",
    ),
    _E.NOTES_READ: _closed({"note_id": _words(MAX_NOTE_ID_LENGTH)}, "note_id"),
    _E.NOTES_APPEND: _closed({"text": _words(MAX_NOTE_APPEND_LENGTH)}, "text"),
    _E.TODO_LIST: _closed({"list": _TODO_LIST}),
    _E.TODO_ADD: _TODO_ITEM,
    _E.TODO_DONE: _TODO_ITEM,
    _E.SEND_TO_PHONE: _closed(
        {
            "person": {**_words(PHONE_TEXT_LENGTHS["person"]), "description": _PERSON_MEANING},
            "text": {**_words(PHONE_TEXT_LENGTHS["text"]), "description": _PHONE_TEXT_MEANING},
            "title": {**_words(PHONE_TEXT_LENGTHS["title"]), "description": _PHONE_TITLE_MEANING},
            "destination": {
                **_words(PHONE_TEXT_LENGTHS["destination"]),
                "description": _DESTINATION_MEANING,
            },
            "mode": {"enum": [mode.value for mode in TravelMode], "description": _MODE_MEANING},
        },
        "person",
        "text",
    ),
    _E.SAY_IN_ROOM: _closed(
        {
            "room": {
                **_words(MAX_ROOM_NAME_LENGTH),
                "description": "one of the rooms this tool's description lists, as written there",
            },
            "text": {
                **_words(MAX_SPOKEN_TEXT_LENGTH),
                "description": "the one line to say there, in the person's words; no line breaks",
            },
        },
        "room",
        "text",
    ),
}

TOOL_SCHEMAS: Mapping[EntryPoint, JsonObject] = MappingProxyType(
    {tool: frozen_object(schema) for tool, schema in _SCHEMAS.items()}
)
"""The `inputSchema` of every tool, by entry point. Its fragments are shared: hand out
`input_schema(tool)`, never these objects."""


def input_schema(tool: EntryPoint) -> dict[str, JsonValue]:
    """A tool's schema as a deep copy the caller owns. Raises `KeyError` for a non-tool."""
    return copy.deepcopy(dict(TOOL_SCHEMAS[tool]))

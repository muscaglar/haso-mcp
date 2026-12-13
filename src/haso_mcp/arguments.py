"""Raw tool arguments into domain requests, validated against each tool's published schema.

Every refusal is an `InvalidValueError` whose text names a field's path and the rule it broke,
never a value or an unknown key: the client wrote both.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import cast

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
    MAX_SCENE_NAME_LENGTH,
    MAX_TAIL_LIMIT,
    MAX_TODO_ITEM_LENGTH,
    MAX_TODO_LIST_NAME_LENGTH,
    MAX_UTTERANCE_LENGTH,
    PHONE_TEXT_LENGTHS,
    AckResult,
    ActionKind,
    ActRequest,
    AgendaRange,
    ClientId,
    EntityId,
    ExplainedAction,
    ExplainRequest,
    FindRequest,
    HistoryRequest,
    IdempotencyKey,
    InvalidValueError,
    LightLook,
    ListingKind,
    ListingRequest,
    NodeManifest,
    NotesSearchRequest,
    OutboxAck,
    OutboxItemId,
    PhoneMessageRequest,
    QueryKind,
    ReadQuery,
    RoutineId,
    RoutineRequest,
    RunSceneRequest,
    SaveSceneRequest,
    TailRequest,
    TargetSelector,
    TodoItemRequest,
    TravelMode,
    UndoRequest,
    UtteranceRequest,
    WeatherRequest,
    WeatherWhen,
    color_named,
    kelvin_named,
    parse_entity_id,
    printable_line,
)

_ROOT = "arguments"
_ACTION_KEYS = ("action", "targets", "value", "unit", "light")
_TARGET_KEYS = ("entity_ids", "area", "domain", "name")
_LOOK_KEYS = ("brightness", "color_temp", "color")


class _Fields:
    """One JSON object of arguments, read field by field against its schema.

    Construction refuses a non-object and any key not in `allowed`; every reader raises
    `InvalidValueError`.
    """

    def __init__(self, raw: object, path: str, *allowed: str) -> None:
        if not isinstance(raw, Mapping):
            raise InvalidValueError(f"{path} must be an object")
        self._raw = cast("Mapping[object, object]", raw)
        self.path = path
        if any(key not in allowed for key in self._raw):
            listed = ", ".join(allowed) or "no key at all"
            raise InvalidValueError(f"{path} accepts only: {listed}")

    def has(self, key: str) -> bool:
        """Whether the client sent this field at all."""
        return key in self._raw

    def text(self, key: str, *, least: int = 0, most: int | None = None) -> str:
        """Read a required string whose length is inside `least..most`."""
        value = self._required(key)
        if not isinstance(value, str):
            raise self._broken(key, "must be a string")
        if len(value) < least or (most is not None and len(value) > most):
            raise self._broken(key, f"must be {_span(least, most)} characters long")
        return value

    def optional_text(self, key: str, *, most: int | None = None) -> str | None:
        """Read a string that may be absent. An explicit null is a wrong type, not an absence."""
        return self.text(key, most=most) if self.has(key) else None

    def sentence(self, key: str) -> str:
        """Read what a person said: 1 to `MAX_UTTERANCE_LENGTH` characters, not blank."""
        value = self.text(key, least=1, most=MAX_UTTERANCE_LENGTH)
        if not value.strip():
            raise self._broken(key, "must not be blank")
        return value

    def flag(self, key: str) -> bool:
        """Read an optional boolean, false when absent. `0`, `"yes"` and null are wrong types."""
        value = self._raw.get(key, False)
        if not isinstance(value, bool):
            raise self._broken(key, "must be true or false")
        return value

    def integer(
        self, key: str, least: int, most: int | None = None, default: int | None = None
    ) -> int:
        """Read an integer inside `least..most`; without a `default` the field is required."""
        if default is not None and not self.has(key):
            return default
        value = self._required(key)
        if isinstance(value, float) and value.is_integer():
            value = int(value)  # `8.0` is an integer to the published JSON Schema, so here too
        if isinstance(value, bool) or not isinstance(value, int):
            raise self._broken(key, "must be an integer")
        if value < least or (most is not None and value > most):
            raise self._broken(key, f"must be {_span(least, most)}")
        return value

    def choice[E: StrEnum](self, key: str, kind: type[E]) -> E:
        """Read a required member of a closed vocabulary, by its wire value."""
        value = self._required(key)
        for member in kind:
            if isinstance(value, str) and value == member.value:
                return member
        raise self._broken(key, f"must be one of: {', '.join(kind)}")

    def amount_or_word(self, key: str) -> float | str | None:
        """Read an optional string or finite number: NaN compares false with every clamp bound."""
        if not self.has(key):
            return None
        value = self._raw[key]
        if isinstance(value, str):
            return value
        amount = _finite(value)
        if amount is None:
            raise self._broken(key, "must be a finite number or a string")
        return amount

    def amount(self, key: str) -> float | None:
        """Read an optional finite number."""
        if not self.has(key):
            return None
        amount = _finite(self._raw[key])
        if amount is None:
            raise self._broken(key, "must be a finite number")
        return amount

    def kelvin(self, key: str) -> float | None:
        """Read an optional colour temperature: a finite number of kelvin, or a word of `WARMTH`."""
        value = self._raw.get(key)
        named = kelvin_named(value) if isinstance(value, str) else None
        if named is not None:
            return float(named)
        if isinstance(value, str):
            raise self._broken(key, "must be kelvin, or one of: warm, neutral, cool")
        return self.amount(key)

    def color(self, key: str) -> tuple[int, int, int] | None:
        """Read an optional colour: a CSS colour name or `#rrggbb`, never black."""
        if not self.has(key):
            return None
        value = self._raw[key]
        found = color_named(value) if isinstance(value, str) else None
        if found is None:
            raise self._broken(key, "must be a colour name such as red, or #rrggbb")
        return found

    def entity_ids(self, key: str, most: int, *, least: int = 0) -> tuple[EntityId, ...]:
        """Read an array of `least..most` entity ids; with `least=0` it may be absent."""
        if least == 0 and not self.has(key):
            return ()
        value = self._required(key)
        if not isinstance(value, list | tuple):
            raise self._broken(key, "must be an array of entity ids")
        items = cast("Sequence[object]", value)
        if not least <= len(items) <= most:
            raise self._broken(key, f"must hold {_span(least, most)} entity ids")
        return tuple(_entity_id(item, f"{self.path}.{key}[]") for item in items)

    def entity_id(self, key: str) -> EntityId:
        """Read one required entity id."""
        return _entity_id(self._required(key), f"{self.path}.{key}")

    def child(self, key: str, *allowed: str) -> _Fields:
        """Read a required nested object that accepts only the `allowed` keys."""
        return _Fields(self._required(key), f"{self.path}.{key}", *allowed)

    def _required(self, key: str) -> object:
        if key not in self._raw:
            raise self._broken(key, "is required")
        return self._raw[key]

    def _broken(self, key: str, rule: str) -> InvalidValueError:
        return InvalidValueError(f"{self.path}.{key} {rule}")


def _span(least: int, most: int | None) -> str:
    return f"at least {least}" if most is None else f"{least} to {most}"


def _finite(value: object) -> float | None:
    """`value` when it is a finite number, else None: never a flag, text or NaN."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        with contextlib.suppress(OverflowError):  # an integer too large for any float
            if math.isfinite(value):
                return value
    return None


def _entity_id(value: object, path: str) -> EntityId:
    # The domain's own refusal quotes the text it was given, so it is dropped, not re-raised.
    if isinstance(value, str):
        with contextlib.suppress(InvalidValueError):
            return parse_entity_id(value)
    raise InvalidValueError(f"{path} must be an entity id such as light.kitchen_ceiling")


def _idempotency_key(fields: _Fields) -> IdempotencyKey:
    key = fields.text("idempotency_key", least=1, most=MAX_IDEMPOTENCY_KEY_LENGTH)
    return IdempotencyKey(key)


def _language(fields: _Fields) -> str:
    return fields.optional_text("language") or DEFAULT_LANGUAGE


def _selector(fields: _Fields, most: int) -> TargetSelector:
    return TargetSelector(
        entity_ids=fields.entity_ids("entity_ids", most),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        name=fields.optional_text("name"),
    )


def _action(fields: _Fields) -> ExplainedAction:
    """Read what `act` and `policy_explain` share: `action`, `targets`, `value`, `unit`, `light`."""
    targets = _selector(fields.child("targets", *_TARGET_KEYS), HARD_WITNESS_MAX_ENTITIES)
    if targets.is_empty:
        raise InvalidValueError(f"{fields.path}.targets must name at least one target")
    kind = fields.choice("action", ActionKind)
    return ExplainedAction(
        kind=kind,
        targets=targets,
        value=fields.amount_or_word("value"),
        unit=fields.optional_text("unit"),
        look=_look(fields, kind),
    )


def _look(fields: _Fields, kind: ActionKind) -> LightLook | None:
    """Read `light`, which goes with `set_light` only; `set_light` takes no `value` or `unit`."""
    if kind is not ActionKind.SET_LIGHT:
        if fields.has("light"):
            raise InvalidValueError(f"{fields.path}.light goes only with the action set_light")
        return None
    if fields.has("value") or fields.has("unit"):
        raise InvalidValueError(f"{fields.path}.value and unit do not go with set_light: use light")
    light = fields.child("light", *_LOOK_KEYS)
    brightness, kelvin = light.amount("brightness"), light.kelvin("color_temp")
    color = light.color("color")
    if brightness is None and kelvin is None and color is None:
        raise InvalidValueError(f"{light.path} must hold brightness, color_temp or color")
    return LightLook(brightness, kelvin, color)


def parse_handle_utterance(arguments: Mapping[str, object]) -> UtteranceRequest:
    """Parse the arguments of `handle_utterance`."""
    fields = _Fields(arguments, _ROOT, "text", "language", "idempotency_key", "dry_run")
    text = fields.sentence("text")
    key = _idempotency_key(fields)
    return UtteranceRequest(text, key, _language(fields), fields.flag("dry_run"))


def parse_act(arguments: Mapping[str, object]) -> ActRequest:
    """Parse the arguments of `act`. A selector that names nothing at all is refused here."""
    fields = _Fields(arguments, _ROOT, *_ACTION_KEYS, "idempotency_key", "dry_run")
    action = _action(fields)
    key, dry_run = _idempotency_key(fields), fields.flag("dry_run")
    return ActRequest(
        action.kind, action.targets, key, action.value, action.unit, dry_run, action.look
    )


def parse_run_routine(arguments: Mapping[str, object]) -> RoutineRequest:
    """Parse the arguments of `run_routine`. Whether the routine exists is policy's question."""
    fields = _Fields(arguments, _ROOT, "routine", "idempotency_key", "dry_run")
    routine = RoutineId(fields.text("routine"))
    return RoutineRequest(routine, _idempotency_key(fields), fields.flag("dry_run"))


def parse_run_scene(arguments: Mapping[str, object]) -> RunSceneRequest:
    """Parse the arguments of `run_scene`. Whether a scene has that name is the use case's call."""
    fields = _Fields(arguments, _ROOT, "scene", "idempotency_key", "dry_run")
    scene = fields.text("scene", least=1, most=MAX_SCENE_NAME_LENGTH)
    return RunSceneRequest(scene, _idempotency_key(fields), fields.flag("dry_run"))


def parse_save_scene(arguments: Mapping[str, object]) -> SaveSceneRequest:
    """Parse the arguments of `save_scene`: a name and an area, each the use case's to judge."""
    fields = _Fields(arguments, _ROOT, "name", "area")
    name = fields.text("name", least=1, most=MAX_SCENE_NAME_LENGTH)
    return SaveSceneRequest(name, fields.optional_text("area"))


def parse_undo(arguments: Mapping[str, object]) -> UndoRequest:
    """Parse the arguments of `undo`: a key, and nothing else. WHAT is undone is no argument."""
    return UndoRequest(_idempotency_key(_Fields(arguments, _ROOT, "idempotency_key")))


def parse_find(arguments: Mapping[str, object]) -> FindRequest:
    """Parse the arguments of `find`."""
    fields = _Fields(arguments, _ROOT, "query", "area", "domain", "limit")
    return FindRequest(
        query=fields.optional_text("query"),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        limit=fields.integer("limit", 1, MAX_FIND_LIMIT, MAX_FIND_LIMIT),
    )


def parse_query(arguments: Mapping[str, object]) -> ReadQuery:
    """Parse the arguments of `query`. No target at all means the caller's own room."""
    keys = ("kind", "entity_ids", "area", "domain", "state", "period_hours")
    fields = _Fields(arguments, _ROOT, *keys)
    return ReadQuery(
        kind=fields.choice("kind", QueryKind),
        targets=_selector(fields, MAX_QUERY_ENTITIES),
        state=fields.optional_text("state"),
        period_hours=fields.integer("period_hours", 1, MAX_PERIOD_HOURS, DEFAULT_PERIOD_HOURS),
    )


def parse_weather(arguments: Mapping[str, object]) -> WeatherRequest:
    """Parse the arguments of `weather`: the period, and nothing a caller could aim with."""
    return WeatherRequest(_Fields(arguments, _ROOT, "when").choice("when", WeatherWhen))


def parse_location(arguments: Mapping[str, object]) -> None:
    """Parse the arguments of `location`: there are none, and any key is refused."""
    _Fields(arguments, _ROOT)


def parse_node_hello(arguments: Mapping[str, object]) -> NodeManifest:
    """Parse the arguments of `node_hello` into the node's manifest."""
    keys = ("name", "version", "contract_min", "contract_max")
    manifest = _Fields(arguments, _ROOT, "manifest").child("manifest", *keys)
    return NodeManifest(
        name=manifest.text("name", most=MAX_NODE_NAME_LENGTH),
        version=manifest.text("version", most=MAX_NODE_NAME_LENGTH),
        contract_min=manifest.integer("contract_min", 1, MAX_CONTRACT_NUMBER),
        contract_max=manifest.integer("contract_max", 1, MAX_CONTRACT_NUMBER),
    )


def parse_outbox_ack(arguments: Mapping[str, object]) -> OutboxAck:
    """Parse the arguments of `outbox_ack`; `answer` is checked, then dropped, so never logged."""
    fields = _Fields(arguments, _ROOT, "id", "result", "answer")
    fields.optional_text("answer", most=MAX_ACK_ANSWER_LENGTH)
    result = fields.choice("result", AckResult)
    return OutboxAck(OutboxItemId(fields.text("id")), result)


def parse_registry_list(arguments: Mapping[str, object]) -> ListingRequest:
    """Parse the arguments of `registry_list`."""
    fields = _Fields(arguments, _ROOT, "kind", "area", "domain", "limit")
    return ListingRequest(
        kind=fields.choice("kind", ListingKind),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        limit=fields.integer("limit", 1, MAX_LISTING_LIMIT, DEFAULT_ROWS),
    )


def parse_entity_get(arguments: Mapping[str, object]) -> EntityId:
    """Parse the arguments of `entity_get`: one entity id."""
    return _Fields(arguments, _ROOT, "entity_id").entity_id("entity_id")


def parse_history(arguments: Mapping[str, object]) -> HistoryRequest:
    """Parse the arguments of `history` and `logbook`. The request type refuses occupancy ids."""
    fields = _Fields(arguments, _ROOT, "entity_ids", "period_hours")
    return HistoryRequest(
        entity_ids=fields.entity_ids("entity_ids", MAX_HISTORY_ENTITIES, least=1),
        period_hours=fields.integer("period_hours", 1, MAX_HISTORY_HOURS, DEFAULT_PERIOD_HOURS),
    )


def parse_tail(arguments: Mapping[str, object]) -> TailRequest:
    """Parse the arguments of `system_log` and of `audit_tail`: how many rows."""
    fields = _Fields(arguments, _ROOT, "limit")
    return TailRequest(fields.integer("limit", 1, MAX_TAIL_LIMIT, DEFAULT_ROWS))


def parse_policy_explain(arguments: Mapping[str, object]) -> ExplainRequest:
    """Parse the arguments of `policy_explain`: a client, and one utterance or one action."""
    fields = _Fields(arguments, _ROOT, "client", "utterance", "language", "action")
    action = _action(fields.child("action", *_ACTION_KEYS)) if fields.has("action") else None
    return ExplainRequest(
        client_id=ClientId(fields.text("client")),
        utterance=fields.sentence("utterance") if fields.has("utterance") else None,
        action=action,
        language=_language(fields),
    )


def parse_agenda(arguments: Mapping[str, object]) -> AgendaRange:
    """Parse the arguments of `agenda`: which days."""
    return _Fields(arguments, _ROOT, "range").choice("range", AgendaRange)


def parse_notes_search(arguments: Mapping[str, object]) -> NotesSearchRequest:
    """Parse the arguments of `notes_search`. The query is a substring, never a pattern."""
    fields = _Fields(arguments, _ROOT, "query", "limit")
    return NotesSearchRequest(
        query=fields.text("query", least=1, most=MAX_NOTE_QUERY_LENGTH),
        limit=fields.integer("limit", 1, MAX_NOTE_HITS, MAX_NOTE_HITS),
    )


def parse_notes_read(arguments: Mapping[str, object]) -> str:
    """Parse the arguments of `notes_read`: an id. Whether it names a note is the store's call."""
    return _Fields(arguments, _ROOT, "note_id").text("note_id", least=1, most=MAX_NOTE_ID_LENGTH)


def parse_notes_append(arguments: Mapping[str, object]) -> str:
    """Parse the arguments of `notes_append`: the line to add, not blank."""
    fields = _Fields(arguments, _ROOT, "text")
    text = fields.text("text", least=1, most=MAX_NOTE_APPEND_LENGTH)
    if not text.strip():
        raise InvalidValueError(f"{_ROOT}.text must not be blank")
    return text


def _todo_list_name(fields: _Fields) -> str | None:
    """Which list, by the owner's name for it. Whether there is one is the use case's call."""
    if not fields.has("list"):
        return None
    return fields.text("list", least=1, most=MAX_TODO_LIST_NAME_LENGTH)


def parse_todo_list(arguments: Mapping[str, object]) -> str | None:
    """Parse the arguments of `todo_list`: a list's name, or None for the default list."""
    return _todo_list_name(_Fields(arguments, _ROOT, "list"))


def parse_todo_item(arguments: Mapping[str, object]) -> TodoItemRequest:
    """Parse the arguments of `todo_add` and `todo_done`: the item as one clean line, and a list."""
    fields = _Fields(arguments, _ROOT, "item", "list")
    item = printable_line(fields.text("item", least=1, most=MAX_TODO_ITEM_LENGTH))
    if not item:  # line breaks and control characters went, and nothing was left
        raise InvalidValueError(f"{_ROOT}.item must not be blank")
    return TodoItemRequest(item, _todo_list_name(fields))


def parse_send_to_phone(arguments: Mapping[str, object]) -> PhoneMessageRequest:
    """Parse the arguments of `send_to_phone`: four texts, each as one clean line, and a mode."""
    fields = _Fields(arguments, _ROOT, *PHONE_TEXT_LENGTHS, "mode")
    lines = {
        key: printable_line(fields.text(key, least=1, most=most))
        for key, most in PHONE_TEXT_LENGTHS.items()
        if key in ("person", "text") or fields.has(key)  # the two that are required
    }
    mode = fields.choice("mode", TravelMode) if fields.has("mode") else None
    # The request refuses a line left blank, a command word, and a mode without a destination.
    return PhoneMessageRequest(**lines, mode=mode)

"""Raw tool arguments into domain requests, validated against each tool's published schema.

Every refusal is an `InvalidValueError` whose text names a field's path and the rule it broke,
never a value or an unknown key: the client wrote both.
"""

from __future__ import annotations

from collections.abc import Mapping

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
    SayInRoomRequest,
    TailRequest,
    TargetSelector,
    TodoItemRequest,
    TravelMode,
    UndoRequest,
    UtteranceRequest,
    WeatherRequest,
    WeatherWhen,
    printable_line,
    spoken_line,
)
from haso_mcp.argument_fields import MAX_LANGUAGE_LENGTH, Fields

_ROOT = "arguments"
_ACTION_KEYS = ("action", "targets", "value", "unit", "light")
_TARGET_KEYS = ("entity_ids", "area", "domain", "name")
_LOOK_KEYS = ("brightness", "color_temp", "color")


def _idempotency_key(fields: Fields) -> IdempotencyKey:
    key = fields.text("idempotency_key", least=1, most=MAX_IDEMPOTENCY_KEY_LENGTH)
    return IdempotencyKey(key)


def _language(fields: Fields) -> str:
    return fields.optional_text("language", most=MAX_LANGUAGE_LENGTH) or DEFAULT_LANGUAGE


def _selector(fields: Fields, most: int) -> TargetSelector:
    return TargetSelector(
        entity_ids=fields.entity_ids("entity_ids", most),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        name=fields.optional_text("name"),
    )


def _action(fields: Fields) -> ExplainedAction:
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


def _look(fields: Fields, kind: ActionKind) -> LightLook | None:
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
    fields = Fields(arguments, _ROOT, "text", "language", "idempotency_key", "dry_run")
    text = fields.sentence("text")
    key = _idempotency_key(fields)
    return UtteranceRequest(text, key, _language(fields), fields.flag("dry_run"))


def parse_act(arguments: Mapping[str, object]) -> ActRequest:
    """Parse the arguments of `act`. A selector that names nothing at all is refused here."""
    fields = Fields(arguments, _ROOT, *_ACTION_KEYS, "idempotency_key", "dry_run")
    action = _action(fields)
    key, dry_run = _idempotency_key(fields), fields.flag("dry_run")
    return ActRequest(
        action.kind, action.targets, key, action.value, action.unit, dry_run, action.look
    )


def parse_run_routine(arguments: Mapping[str, object]) -> RoutineRequest:
    """Parse the arguments of `run_routine`. Whether the routine exists is policy's question.

    So is whether it takes a length of time, and within which limits.
    """
    fields = Fields(arguments, _ROOT, "routine", "for_minutes", "idempotency_key", "dry_run")
    routine = RoutineId(fields.text("routine"))
    # A length that cannot be read is refused, `null` too: it is never taken for none.
    timed = fields.has("for_minutes")
    minutes = fields.integer("for_minutes", 1, MAX_ROUTINE_MINUTES) if timed else None
    return RoutineRequest(routine, _idempotency_key(fields), fields.flag("dry_run"), minutes)


def parse_run_scene(arguments: Mapping[str, object]) -> RunSceneRequest:
    """Parse the arguments of `run_scene`. Whether a scene has that name is the use case's call."""
    fields = Fields(arguments, _ROOT, "scene", "idempotency_key", "dry_run")
    scene = fields.text("scene", least=1, most=MAX_SCENE_NAME_LENGTH)
    return RunSceneRequest(scene, _idempotency_key(fields), fields.flag("dry_run"))


def parse_save_scene(arguments: Mapping[str, object]) -> SaveSceneRequest:
    """Parse the arguments of `save_scene`: a name and an area, each the use case's to judge."""
    fields = Fields(arguments, _ROOT, "name", "area")
    name = fields.text("name", least=1, most=MAX_SCENE_NAME_LENGTH)
    return SaveSceneRequest(name, fields.optional_text("area"))


def parse_undo(arguments: Mapping[str, object]) -> UndoRequest:
    """Parse the arguments of `undo`: a key, and nothing else. WHAT is undone is no argument."""
    return UndoRequest(_idempotency_key(Fields(arguments, _ROOT, "idempotency_key")))


def parse_find(arguments: Mapping[str, object]) -> FindRequest:
    """Parse the arguments of `find`."""
    fields = Fields(arguments, _ROOT, "query", "area", "domain", "limit")
    return FindRequest(
        query=fields.optional_text("query"),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        limit=fields.integer("limit", 1, MAX_FIND_LIMIT, MAX_FIND_LIMIT),
    )


def parse_query(arguments: Mapping[str, object]) -> ReadQuery:
    """Parse the arguments of `query`. No target at all means the caller's own room."""
    keys = ("kind", "entity_ids", "area", "domain", "state", "period_hours")
    fields = Fields(arguments, _ROOT, *keys)
    return ReadQuery(
        kind=fields.choice("kind", QueryKind),
        targets=_selector(fields, MAX_QUERY_ENTITIES),
        state=fields.optional_text("state"),
        period_hours=fields.integer("period_hours", 1, MAX_PERIOD_HOURS, DEFAULT_PERIOD_HOURS),
    )


def parse_weather(arguments: Mapping[str, object]) -> WeatherRequest:
    """Parse the arguments of `weather`: the period, and nothing a caller could aim with."""
    return WeatherRequest(Fields(arguments, _ROOT, "when").choice("when", WeatherWhen))


def parse_location(arguments: Mapping[str, object]) -> None:
    """Parse the arguments of `location`: there are none, and any key is refused."""
    Fields(arguments, _ROOT)


def parse_node_hello(arguments: Mapping[str, object]) -> NodeManifest:
    """Parse the arguments of `node_hello` into the node's manifest."""
    keys = ("name", "version", "contract_min", "contract_max")
    manifest = Fields(arguments, _ROOT, "manifest").child("manifest", *keys)
    return NodeManifest(
        name=manifest.text("name", most=MAX_NODE_NAME_LENGTH),
        version=manifest.text("version", most=MAX_NODE_NAME_LENGTH),
        contract_min=manifest.integer("contract_min", 1, MAX_CONTRACT_NUMBER),
        contract_max=manifest.integer("contract_max", 1, MAX_CONTRACT_NUMBER),
    )


def parse_outbox_ack(arguments: Mapping[str, object]) -> OutboxAck:
    """Parse the arguments of `outbox_ack`; `answer` is checked, then dropped, so never logged."""
    fields = Fields(arguments, _ROOT, "id", "result", "answer")
    fields.optional_text("answer", most=MAX_ACK_ANSWER_LENGTH)
    result = fields.choice("result", AckResult)
    return OutboxAck(OutboxItemId(fields.text("id")), result)


def parse_registry_list(arguments: Mapping[str, object]) -> ListingRequest:
    """Parse the arguments of `registry_list`."""
    fields = Fields(arguments, _ROOT, "kind", "area", "domain", "limit")
    return ListingRequest(
        kind=fields.choice("kind", ListingKind),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        limit=fields.integer("limit", 1, MAX_LISTING_LIMIT, DEFAULT_ROWS),
    )


def parse_entity_get(arguments: Mapping[str, object]) -> EntityId:
    """Parse the arguments of `entity_get`: one entity id."""
    return Fields(arguments, _ROOT, "entity_id").entity_id("entity_id")


def parse_history(arguments: Mapping[str, object]) -> HistoryRequest:
    """Parse the arguments of `history` and `logbook`. The request type refuses occupancy ids."""
    fields = Fields(arguments, _ROOT, "entity_ids", "period_hours")
    return HistoryRequest(
        entity_ids=fields.entity_ids("entity_ids", MAX_HISTORY_ENTITIES, least=1),
        period_hours=fields.integer("period_hours", 1, MAX_HISTORY_HOURS, DEFAULT_PERIOD_HOURS),
    )


def parse_tail(arguments: Mapping[str, object]) -> TailRequest:
    """Parse the arguments of `system_log` and of `audit_tail`: how many rows."""
    fields = Fields(arguments, _ROOT, "limit")
    return TailRequest(fields.integer("limit", 1, MAX_TAIL_LIMIT, DEFAULT_ROWS))


def parse_policy_explain(arguments: Mapping[str, object]) -> ExplainRequest:
    """Parse the arguments of `policy_explain`: a client, and one utterance or one action."""
    fields = Fields(arguments, _ROOT, "client", "utterance", "language", "action")
    action = _action(fields.child("action", *_ACTION_KEYS)) if fields.has("action") else None
    return ExplainRequest(
        client_id=ClientId(fields.text("client")),
        utterance=fields.sentence("utterance") if fields.has("utterance") else None,
        action=action,
        language=_language(fields),
    )


def parse_agenda(arguments: Mapping[str, object]) -> AgendaRange:
    """Parse the arguments of `agenda`: which days."""
    return Fields(arguments, _ROOT, "range").choice("range", AgendaRange)


def parse_notes_search(arguments: Mapping[str, object]) -> NotesSearchRequest:
    """Parse the arguments of `notes_search`. The query is a substring, never a pattern."""
    fields = Fields(arguments, _ROOT, "query", "limit")
    return NotesSearchRequest(
        query=fields.text("query", least=1, most=MAX_NOTE_QUERY_LENGTH),
        limit=fields.integer("limit", 1, MAX_NOTE_HITS, MAX_NOTE_HITS),
    )


def parse_notes_read(arguments: Mapping[str, object]) -> str:
    """Parse the arguments of `notes_read`: an id. Whether it names a note is the store's call."""
    return Fields(arguments, _ROOT, "note_id").text("note_id", least=1, most=MAX_NOTE_ID_LENGTH)


def parse_notes_append(arguments: Mapping[str, object]) -> str:
    """Parse the arguments of `notes_append`: the line to add, not blank."""
    fields = Fields(arguments, _ROOT, "text")
    text = fields.text("text", least=1, most=MAX_NOTE_APPEND_LENGTH)
    if not text.strip():
        raise InvalidValueError(f"{_ROOT}.text must not be blank")
    return text


def _todo_list_name(fields: Fields) -> str | None:
    """Which list, by the owner's name for it. Whether there is one is the use case's call."""
    if not fields.has("list"):
        return None
    return fields.text("list", least=1, most=MAX_TODO_LIST_NAME_LENGTH)


def parse_todo_list(arguments: Mapping[str, object]) -> str | None:
    """Parse the arguments of `todo_list`: a list's name, or None for the default list."""
    return _todo_list_name(Fields(arguments, _ROOT, "list"))


def parse_todo_item(arguments: Mapping[str, object]) -> TodoItemRequest:
    """Parse the arguments of `todo_add` and `todo_done`: the item, what else, and a list."""
    fields = Fields(arguments, _ROOT, "item", "also", "list")
    also = fields.texts("also", TodoItemRequest.MOST_AT_ONCE - 1, each=MAX_TODO_ITEM_LENGTH)
    item = printable_line(fields.text("item", least=1, most=MAX_TODO_ITEM_LENGTH))
    more = tuple(printable_line(each) for each in also)
    if not all((item, *more)):  # line breaks and control characters went, and nothing was left
        raise InvalidValueError(f"{_ROOT}.{'also' if item else 'item'} must not be blank")
    return TodoItemRequest(item, _todo_list_name(fields), more)


def parse_send_to_phone(arguments: Mapping[str, object]) -> PhoneMessageRequest:
    """Parse the arguments of `send_to_phone`: four texts, each as one clean line, and a mode."""
    fields = Fields(arguments, _ROOT, *PHONE_TEXT_LENGTHS, "mode")
    lines = {
        key: printable_line(fields.text(key, least=1, most=most))
        for key, most in PHONE_TEXT_LENGTHS.items()
        if key in ("person", "text") or fields.has(key)  # the two that are required
    }
    mode = fields.choice("mode", TravelMode) if fields.has("mode") else None
    # The request refuses a line left blank, a command word, and a mode without a destination.
    return PhoneMessageRequest(**lines, mode=mode)


def parse_say_in_room(arguments: Mapping[str, object]) -> SayInRoomRequest:
    """Parse the arguments of `say_in_room`: a room's name, and ONE line, refused if it is not."""
    fields = Fields(arguments, _ROOT, "room", "text")
    room = fields.text("room", least=1, most=MAX_ROOM_NAME_LENGTH)
    asked = fields.text("text", least=1, most=MAX_SPOKEN_TEXT_LENGTH)
    try:  # never cleaned: a sentence is said as it was asked, or not at all
        text = spoken_line(asked)
    except InvalidValueError as refused:  # its reason is a fixed phrase, never the value
        raise InvalidValueError(f"{_ROOT}.text {refused}") from None
    return SayInRoomRequest(room, text)

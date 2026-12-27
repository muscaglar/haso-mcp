"""`encode`: a typed request becomes the frames that ask Home Assistant for it.

The table of requests is closed, sentences are only ever RECOGNISED (the commands that process one
are deliberately absent), and the one actuating frame is checked again on its way out.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from types import MappingProxyType
from typing import Any

from haso_house.domain import (
    SERVICE_DATA,
    TARGET_KEYS,
    AddTodoItem,
    CallService,
    CompleteTodoItem,
    FetchHistory,
    FetchLocation,
    FetchLogbook,
    FetchNotifyActions,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    GetCalendarEvents,
    GetTodoItems,
    GetWeatherForecast,
    HaRequest,
    HouseService,
    InvalidValueError,
    JsonObject,
    JsonValue,
    NotifyPhone,
    RecogniseSentence,
    RecorderWindow,
    StartSpeechScript,
    entity_domain,
    parse_entity_id,
)
from haso_house.ha.commands.registries import enabled_entity_ids
from haso_house.ha.commands.speech import speech_frames
from haso_house.ports import HouseError

CODEC_REFUSED_REQUEST = "codec_refused_request"
"""The short code a caller of the link sees when this codec, not Home Assistant, refused."""

ENTRIES_PER_FRAME = 200
"""Most entities one extended-entries frame asks about: a big house is read in several frames."""

_FINE_STATISTICS_UP_TO = timedelta(hours=24)
_STATE_DUMP: JsonObject = MappingProxyType({"type": "get_states"})
_CORE_CONFIG: JsonObject = MappingProxyType({"type": "get_config"})
"""Home Assistant's own configuration, of which the decoder keeps the location and no more."""
_REGISTRY_FRAMES: tuple[JsonObject, ...] = (
    MappingProxyType({"type": "config/entity_registry/list"}),
    MappingProxyType({"type": "config/device_registry/list"}),
    MappingProxyType({"type": "config/area_registry/list"}),
    _STATE_DUMP,
)

type _Encoder = Callable[[Any], tuple[JsonObject, ...]]


class HaEncodeError(HouseError):
    """The codec refused to write a frame for a request; nothing was sent.

    For an actuating request this is a security refusal: the frame was not the call policy approved.
    """


def encode(request: HaRequest[Any]) -> tuple[JsonObject, ...]:
    """Return the frames that ask for `request`, in the order their results are decoded.

    Raises:
        HaEncodeError: An unknown request type, or an actuating request outside the frozen table.
    """
    encoder = _ENCODERS.get(type(request))
    if encoder is None:
        raise HaEncodeError(f"{type(request).__name__} is not a request this codec can send")
    return encoder(request)


def follow_up(request: HaRequest[Any], results: Sequence[JsonValue]) -> tuple[JsonObject, ...]:
    """Return the frames that can only be written once the first results are in.

    Only the registries have any: extended entries are asked for by the ids in the entity list.

    Raises:
        HaDecodeError: The entity list the ids are read from has the wrong shape.
    """
    if not isinstance(request, FetchRegistries):
        return ()
    ids = enabled_entity_ids(results[0] if results else None)
    return tuple(
        {
            "type": "config/entity_registry/get_entries",
            "entity_ids": list(ids[start : start + ENTRIES_PER_FRAME]),
        }
        for start in range(0, len(ids), ENTRIES_PER_FRAME)
    )


def _call_service(request: CallService) -> tuple[JsonObject, ...]:
    call = request.call
    service = _frozen_service(call.service)
    frame: dict[str, JsonValue] = {
        "type": "call_service",
        "domain": service.domain,
        "service": service.service,
        "target": {"entity_id": _explicit_ids(service, call.entity_ids)},
    }
    data = _allowed_data(service, call.data)
    if data and service is HouseService.SCRIPT_TURN_ON:
        # A routine's length: the script's own variable. As a key of its own Home Assistant
        # would refuse the call.
        data = {"variables": data}
    if data:
        frame["service_data"] = data
    return (frame,)


def _frozen_service(candidate: object) -> HouseService:
    if isinstance(candidate, HouseService):
        return candidate
    raise HaEncodeError("the service is not a member of the frozen service table")


def _explicit_ids(service: HouseService, candidates: Sequence[str]) -> list[JsonValue]:
    if not candidates:
        raise HaEncodeError("a service call needs at least one explicit entity id")
    for candidate in candidates:
        try:
            entity_id = parse_entity_id(candidate)
        except InvalidValueError as error:
            raise HaEncodeError("a target is not one explicit entity id") from error
        if entity_domain(entity_id) != service.domain:
            raise HaEncodeError(f"{service.dotted} cannot target an entity of another domain")
    return list(candidates)


def _allowed_data(service: HouseService, data: JsonObject) -> dict[str, JsonValue]:
    # Home Assistant merges a call's data into its target, so a target key in the data would
    # widen the call after policy checked it. Refused here whatever else the data holds.
    widening = sorted(TARGET_KEYS & set(data))
    if widening:
        raise HaEncodeError(f"service data may never hold the target keys {widening}")
    allowed = SERVICE_DATA[service]
    for key, value in data.items():
        if key not in allowed or not allowed[key].accepts(value):
            raise HaEncodeError(f"{service.dotted} does not accept the data key {key!r} like that")
    return dict(data)


def _window(window: RecorderWindow) -> dict[str, JsonValue]:
    return {"start_time": window.start.isoformat(), "end_time": window.end.isoformat()}


def _history(request: FetchHistory) -> tuple[JsonObject, ...]:
    return (
        {
            "type": "history/history_during_period",
            **_window(request.window),
            "entity_ids": list(request.window.entity_ids),
            "include_start_time_state": True,
            "significant_changes_only": True,
            "minimal_response": True,
            "no_attributes": True,
        },
    )


def _statistics(request: FetchStatistics) -> tuple[JsonObject, ...]:
    window = request.window
    # Five-minute rows exist for about ten days; they make a short window accurate.
    fine = window.end - window.start <= _FINE_STATISTICS_UP_TO
    return (
        {
            "type": "recorder/statistics_during_period",
            **_window(window),
            "statistic_ids": list(window.entity_ids),
            "period": "5minute" if fine else "hour",
            "types": ["min", "max", "mean"],
        },
    )


def _logbook(request: FetchLogbook) -> tuple[JsonObject, ...]:
    window = request.window
    return (
        {"type": "logbook/get_events", **_window(window), "entity_ids": list(window.entity_ids)},
    )


def _recognise(request: RecogniseSentence) -> tuple[JsonObject, ...]:
    frame: dict[str, JsonValue] = {
        "type": "conversation/agent/homeassistant/debug",
        "sentences": [request.text],
        "language": request.language,
    }
    if request.device_id is not None:
        frame["device_id"] = request.device_id  # gives an area-less sentence its area
    return (frame,)


def _calendar(request: GetCalendarEvents) -> tuple[JsonObject, ...]:
    # A response-only read, outside the frozen table of actuating services. It changes nothing.
    window = request.window
    return (
        {
            "type": "call_service",
            "domain": "calendar",
            "service": "get_events",
            "target": {"entity_id": [request.entity_id]},
            "service_data": {
                "start_date_time": window.start.isoformat(),
                "end_date_time": window.end.isoformat(),
            },
            "return_response": True,
        },
    )


def _weather(request: GetWeatherForecast) -> tuple[JsonObject, ...]:
    # The other response-only read. Domain and service are written HERE and nowhere else, and
    # the one target is the entity the request was built for: nothing of it is a caller's.
    return (
        {
            "type": "call_service",
            "domain": "weather",
            "service": "get_forecasts",
            "target": {"entity_id": [request.entity_id]},
            "service_data": {"type": request.forecast.value},
            "return_response": True,
        },
    )


def _todo(
    request: GetTodoItems | AddTodoItem | CompleteTodoItem, service: str, data: JsonObject
) -> dict[str, JsonValue]:
    # The household's own narrow path, outside the frozen table. The domain is written HERE, the
    # one target is the to-do list the request was built for, and each service has ONE shape.
    return {
        "type": "call_service",
        "domain": "todo",
        "service": service,
        "target": {"entity_id": [request.entity_id]},
        "service_data": data,
    }


def _todo_items(request: GetTodoItems) -> tuple[JsonObject, ...]:
    frame = _todo(request, "get_items", {"status": ["needs_action"]})
    return (frame | {"return_response": True},)


def _todo_add(request: AddTodoItem) -> tuple[JsonObject, ...]:
    return (_todo(request, "add_item", {"item": request.summary}),)


def _todo_complete(request: CompleteTodoItem) -> tuple[JsonObject, ...]:
    return (_todo(request, "update_item", {"item": request.item, "status": "completed"}),)


def _notify(request: NotifyPhone) -> tuple[JsonObject, ...]:
    # A push to ONE phone, outside the frozen table. The domain is written HERE, the service is an
    # action household.yaml names, and there is no target: the action IS the phone. `data` is what
    # the push derives from its own fields: a group and, with directions, a tag and the one link
    # (as `url` for iOS and `clickAction` for Android), and no more.
    push = request.push
    data: dict[str, JsonValue] = {"message": push.message}
    if push.title is not None:
        data["title"] = push.title
    data["data"] = push.data
    return (
        {
            "type": "call_service",
            "domain": "notify",
            "service": request.action,
            "service_data": data,
        },
    )


_ENCODERS: Mapping[type[HaRequest[Any]], _Encoder] = MappingProxyType(
    {
        CallService: _call_service,
        FetchRegistries: lambda _: _REGISTRY_FRAMES,
        FetchStates: lambda _: (_STATE_DUMP,),
        FetchState: lambda _: (_STATE_DUMP,),  # there is no command for one state
        FetchHistory: _history,
        FetchStatistics: _statistics,
        FetchLogbook: _logbook,
        FetchSystemLog: lambda _: ({"type": "system_log/list"},),
        FetchLocation: lambda _: (_CORE_CONFIG,),
        FetchNotifyActions: lambda _: ({"type": "get_services"},),
        RecogniseSentence: _recognise,
        GetCalendarEvents: _calendar,
        GetWeatherForecast: _weather,
        GetTodoItems: _todo_items,
        AddTodoItem: _todo_add,
        CompleteTodoItem: _todo_complete,
        NotifyPhone: _notify,
        StartSpeechScript: speech_frames,
    }
)

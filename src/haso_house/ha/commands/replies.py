"""`decode`: the results Home Assistant sent back become the typed reply of the request."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, TypeGuard, cast

from haso_house.domain.entities import EntityState
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import (
    CallService,
    FetchHistory,
    FetchLogbook,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    HaRequest,
    RecogniseSentence,
)
from haso_house.domain.ids import EntityId, parse_entity_id
from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.domain.recognition import Recognition, RecognitionSource
from haso_house.ha.commands import recorder_replies, registries
from haso_house.ha.commands.errors import HaDecodeError
from haso_house.ha.commands.json_fields import as_list, as_object, optional_text
from haso_house.ha.commands.states import states_from

type _Decoder = Callable[[Any, Sequence[JsonValue]], object]

_TRIGGER = "trigger"


def decode[ReplyT](request: HaRequest[ReplyT], results: Sequence[JsonValue]) -> ReplyT:
    """Return the typed reply of `request` from the results of its frames, in frame order.

    `results` holds one result per frame of `encode`, then one per frame of `follow_up`.

    Raises:
        HaDecodeError: An unknown request type, a missing result, or a result whose shape is not
            what Home Assistant is known to send. The message never repeats the content.
    """
    decoder = _DECODERS.get(type(request))
    if decoder is None:
        raise HaDecodeError(f"{type(request).__name__} is not a request this codec can read")
    if not results:
        raise HaDecodeError("there is no result to read")
    return cast("ReplyT", decoder(request, results))


def _one_state(request: FetchState, results: Sequence[JsonValue]) -> EntityState | None:
    wanted = (state for state in states_from(results[0]) if state.entity_id == request.entity_id)
    return next(wanted, None)


def _recognition(_: RecogniseSentence, results: Sequence[JsonValue]) -> Recognition:
    """Read the debugging recogniser's verdict on the one sentence that was sent.

    A sentence trigger is reported as such and never as an intent. A sentence written by the
    owner (`custom`) is an intent like a built-in one: what may be done with an intent is the
    fast path's decision, by intent name. The targets are CANDIDATES (see `Recognition`).
    """
    verdicts = as_list(as_object(results[0], "the recognition reply").get("results"), "results")
    verdict = verdicts[0] if verdicts else None
    if not isinstance(verdict, Mapping) or verdict.get("match") is not True:
        return Recognition(RecognitionSource.NONE)
    if verdict.get("source") == _TRIGGER:
        return Recognition(RecognitionSource.TRIGGER)
    intent = verdict.get("intent")
    name = optional_text(intent if isinstance(intent, Mapping) else None, "name")
    if name is None:
        return Recognition(RecognitionSource.NONE)
    return Recognition(RecognitionSource.BUILTIN, name, _slots(verdict), _candidates(verdict))


def _slots(verdict: JsonObject) -> Mapping[str, str]:
    """Read every slot's CANONICAL value, as text.

    `slots` holds the words as they were SPOKEN ("fifty"); what an intent would receive (50) is
    under `details`. The spoken words are only the fallback.
    """
    slots, details = verdict.get("slots"), verdict.get("details")
    found: dict[str, str] = {}
    for name, spoken in slots.items() if isinstance(slots, Mapping) else ():
        detail = details.get(name) if isinstance(details, Mapping) else None
        canonical = detail.get("value") if isinstance(detail, Mapping) else None
        value = canonical if _is_slot_value(canonical) else spoken
        if _is_slot_value(value):
            found[name] = str(value)
    return MappingProxyType(found)


def _is_slot_value(value: JsonValue) -> TypeGuard[str | int | float]:
    return isinstance(value, str | int | float) and not isinstance(value, bool)


def _candidates(verdict: JsonObject) -> tuple[EntityId, ...]:
    targets = verdict.get("targets")
    candidates: list[EntityId] = []
    for entity_id, target in targets.items() if isinstance(targets, Mapping) else ():
        if isinstance(target, Mapping) and target.get("matched") is True:
            try:
                candidates.append(parse_entity_id(entity_id))
            except InvalidValueError:
                continue  # not an entity this project can name, so not one it could act on
    return tuple(candidates)


_DECODERS: Mapping[type[HaRequest[Any]], _Decoder] = MappingProxyType(
    {
        CallService: lambda _request, _results: None,
        FetchRegistries: lambda _request, results: registries.merge(results),
        FetchStates: lambda _request, results: states_from(results[0]),
        FetchState: _one_state,
        FetchHistory: lambda request, results: recorder_replies.history(request.window, results[0]),
        FetchStatistics: lambda request, results: recorder_replies.statistics(
            request.window, results[0]
        ),
        FetchLogbook: lambda request, results: recorder_replies.logbook(request.window, results[0]),
        FetchSystemLog: lambda _request, results: recorder_replies.system_log(results[0]),
        RecogniseSentence: _recognition,
    }
)

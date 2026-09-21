"""`decode`: the results Home Assistant sent back become the typed reply of the request.

Two rules hold for what Home Assistant remembers (history, statistics, the logbook, the system
log). A reply only ever yields rows about the entities the request named, whatever else it
contains. And a row of the wrong shape raises instead of being skipped: an empty answer would
read as "it never happened", which is worse than no answer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from types import MappingProxyType
from typing import Any, TypeGuard, cast

from haso_house.domain import (
    CallService,
    EntityId,
    EntityState,
    FetchHistory,
    FetchLogbook,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    HaRequest,
    InvalidValueError,
    JsonObject,
    JsonValue,
    LogbookEntry,
    NumericSummary,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
    RecorderWindow,
    StateSample,
    SystemLogEntry,
    SystemLogLevel,
    parse_entity_id,
)
from haso_house.ha.commands import registries
from haso_house.ha.commands.json_fields import (
    HaDecodeError,
    as_list,
    as_object,
    optional_number,
    optional_text,
    states_from,
    text,
    texts,
    utc_from_seconds,
)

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


# --- what Home Assistant remembers: history, statistics, the logbook, the system log


def _history(window: RecorderWindow, result: JsonValue) -> tuple[StateSample, ...]:
    """Return the state CHANGES in a history reply: the newest `max_rows`, oldest first.

    The reply is keyed by entity and uses short field names: `s` the state, `lu` when the row
    was written, `lc` when the state last changed (left out when it equals `lu`). A row that
    repeats the state before it is an attribute update and is not a change.
    """
    samples: list[StateSample] = []
    for entity_id in window.entity_ids:
        previous: str | None = None
        for row in as_list(as_object(result, "the history reply").get(entity_id, ()), "a history"):
            sample = _sample(entity_id, as_object(row, "a history row"))
            if sample.state != previous:
                samples.append(sample)
            previous = sample.state
    return _newest(samples, window.max_rows, lambda sample: sample.at)


def _statistics(window: RecorderWindow, result: JsonValue) -> tuple[NumericSummary, ...]:
    """Return minimum, maximum and mean per entity; an entity without numbers is absent.

    The reply holds one row per period. The mean of the rows' means is the mean of the window,
    because the periods are equally long. The reply carries no unit, so none is reported.
    """
    by_entity = as_object(result, "the statistics reply")
    summaries: list[NumericSummary] = []
    for entity_id in window.entity_ids:
        rows = [
            as_object(row, "a statistics row")
            for row in as_list(by_entity.get(entity_id, ()), "statistics")
        ]
        lows = [low for row in rows if (low := optional_number(row, "min")) is not None]
        highs = [high for row in rows if (high := optional_number(row, "max")) is not None]
        means = [mean for row in rows if (mean := optional_number(row, "mean")) is not None]
        if lows and highs and means:
            summaries.append(
                NumericSummary(entity_id, min(lows), max(highs), sum(means) / len(means))
            )
    return tuple(summaries)


def _logbook(window: RecorderWindow, result: JsonValue) -> tuple[LogbookEntry, ...]:
    """Return the logbook lines of a reply: the newest `max_rows`, oldest first.

    A line about an entity the request did not name is left out. `message` is third-party text.
    """
    entries: list[LogbookEntry] = []
    for value in as_list(result, "the logbook reply"):
        row = as_object(value, "a logbook row")
        entity_id = optional_text(row, "entity_id")
        if entity_id is None or entity_id in window.entity_ids:
            entries.append(_logbook_entry(row, entity_id))
    return _newest(entries, window.max_rows, lambda entry: entry.at)


def _system_log(result: JsonValue) -> tuple[SystemLogEntry, ...]:
    """Return the system log of a reply, newest first. `message` is third-party text."""
    entries = [_log_entry(as_object(row, "a log row")) for row in as_list(result, "the system log")]
    return tuple(sorted(entries, key=lambda entry: entry.at, reverse=True))


def _newest[RowT](rows: list[RowT], limit: int, at: Callable[[RowT], datetime]) -> tuple[RowT, ...]:
    return tuple(sorted(rows, key=at)[-limit:])


def _sample(entity_id: EntityId, row: JsonObject) -> StateSample:
    changed = "lc" if optional_number(row, "lc") is not None else "lu"
    return StateSample(entity_id, text(row, "s"), utc_from_seconds(row, changed))


def _logbook_entry(row: JsonObject, entity_id: str | None) -> LogbookEntry:
    state = optional_text(row, "state")
    message = optional_text(row, "message") or (f"changed to {state}" if state else "")
    return LogbookEntry(
        at=utc_from_seconds(row, "when"),
        name=optional_text(row, "name") or entity_id or "",
        message=message,
        entity_id=None if entity_id is None else EntityId(entity_id),
    )


def _log_entry(row: JsonObject) -> SystemLogEntry:
    try:
        level = SystemLogLevel(text(row, "level").lower())
    except ValueError as error:
        raise HaDecodeError("a log row has a level this project does not know") from error
    count = row.get("count")
    return SystemLogEntry(
        at=utc_from_seconds(row, "timestamp"),
        level=level,
        source=optional_text(row, "name") or "",
        message="\n".join(texts(row, "message")) or (optional_text(row, "message") or ""),
        count=count if isinstance(count, int) and not isinstance(count, bool) else 1,
    )


_DECODERS: Mapping[type[HaRequest[Any]], _Decoder] = MappingProxyType(
    {
        CallService: lambda _request, _results: None,
        FetchRegistries: lambda _request, results: registries.merge(results),
        FetchStates: lambda _request, results: states_from(results[0]),
        FetchState: _one_state,
        FetchHistory: lambda request, results: _history(request.window, results[0]),
        FetchStatistics: lambda request, results: _statistics(request.window, results[0]),
        FetchLogbook: lambda request, results: _logbook(request.window, results[0]),
        FetchSystemLog: lambda _request, results: _system_log(results[0]),
        RecogniseSentence: _recognition,
    }
)

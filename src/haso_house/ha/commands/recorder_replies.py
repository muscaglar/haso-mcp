"""Decoding what Home Assistant remembers: history, statistics, the logbook and the system log.

Two rules hold for every reader here. A reply only ever yields rows about the entities the
request named, whatever else it contains. And a row of the wrong shape raises instead of being
skipped: an empty answer would read as "it never happened", which is worse than no answer.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from haso_house.domain.diagnostics import SystemLogEntry, SystemLogLevel
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.domain.readings import LogbookEntry, NumericSummary, RecorderWindow, StateSample
from haso_house.ha.commands.errors import HaDecodeError
from haso_house.ha.commands.json_fields import (
    as_list,
    as_object,
    optional_number,
    optional_text,
    text,
    texts,
    utc_from_seconds,
)


def history(window: RecorderWindow, result: JsonValue) -> tuple[StateSample, ...]:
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


def statistics(window: RecorderWindow, result: JsonValue) -> tuple[NumericSummary, ...]:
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


def logbook(window: RecorderWindow, result: JsonValue) -> tuple[LogbookEntry, ...]:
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


def system_log(result: JsonValue) -> tuple[SystemLogEntry, ...]:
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

"""The rows of a `find` and of a `query`: what each says of one entity, and when.

Pure functions: no port, no clock, no permission. The entities are readable already (`reads.py`).
A row that holds a reading, a moment or a duration gets its words beside it (`spoken`).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from haso_house.domain import (
    AreaId,
    Entity,
    EntityId,
    EntityState,
    HouseSnapshot,
    JsonValue,
    NumericSummary,
    QueryKind,
    ReadQuery,
    RecorderWindow,
    SpokenForms,
    StateSample,
    with_spoken,
)

DEFAULT_STATE = "on"
"""The state `when_was` and `how_long_on` ask about when the caller names none."""


@dataclass(frozen=True, slots=True)
class Said:
    """The spoken forms in force, and the moment of the call that "today" is said from."""

    forms: SpokenForms
    now: datetime

    def reading(self, state: EntityState | None) -> str | None:
        """The words of a state, or None where it is said as it stands."""
        return None if state is None else self.forms.reading(state.state, _unit_of(state), self.now)

    def moment(self, at: datetime | None) -> str | None:
        """The words of a moment, or None where there is none."""
        return self.forms.moment(at, self.now)


def ids_of(entities: Iterable[Entity]) -> tuple[EntityId, ...]:
    """The ids of `entities`, in their order."""
    return tuple(entity.entity_id for entity in entities)


def by_id(entities: Iterable[Entity]) -> tuple[Entity, ...]:
    """`entities`, ordered by entity id."""
    return tuple(sorted(entities, key=lambda entity: entity.entity_id))


def area_name(area_id: AreaId | None, snapshot: HouseSnapshot) -> str | None:
    """The name of an area, its id where the house has none of that id, None for no area."""
    if area_id is None:
        return None
    area = snapshot.areas.get(area_id)
    return str(area_id) if area is None else area.name


def _named(entity: Entity) -> dict[str, JsonValue]:
    return {"entity_id": entity.entity_id, "name": entity.name}


def state_text(state: EntityState | None) -> str | None:
    """A state as Home Assistant writes it, None where the mirror holds none."""
    return None if state is None else state.state


def untrusted_mark(entities: Iterable[Entity], snapshot: HouseSnapshot) -> dict[str, JsonValue]:
    """`"untrusted": true` when the state of one of `entities` is words, and else nothing.

    A state of Home Assistant's own is one token (`not_home`) or a date and a time. Several words
    are somebody's: a stream's title, a parcel notice, or a sentence that is meant for the model.
    The mark tells the caller, and taints nothing here.
    """
    states = (state_text(snapshot.state(entity.entity_id)) or "" for entity in entities)
    words = any(len(state.split()) > 1 and any(map(str.isalpha, state)) for state in states)
    return {"untrusted": True} if words else {}


def _unit_of(state: EntityState | None) -> str | None:
    unit = None if state is None else state.attributes.get("unit_of_measurement")
    return unit if isinstance(unit, str) else None


def listing(entity: Entity, snapshot: HouseSnapshot, said: Said) -> dict[str, JsonValue]:
    """One hit of `find`."""
    area = area_name(entity.area_id, snapshot)
    held = snapshot.state(entity.entity_id)
    row = _named(entity) | {"area": area, "domain": entity.domain, "state": state_text(held)}
    return with_spoken(row, {"state": said.reading(held)})


def mirror_rows(
    kind: QueryKind, entities: Sequence[Entity], snapshot: HouseSnapshot, said: Said
) -> list[JsonValue]:
    """The rows of `state` and of `summary`: what the mirror holds now."""
    if kind is QueryKind.SUMMARY:
        return _summary_rows(entities, snapshot)
    rows: list[JsonValue] = []
    for entity in entities:
        state = snapshot.state(entity.entity_id)
        row = _named(entity) | {"state": state_text(state)}
        if (unit := _unit_of(state)) is not None:
            row["unit"] = unit
        rows.append(with_spoken(row, {"state": said.reading(state)}))
    return rows


def _summary_rows(entities: Sequence[Entity], snapshot: HouseSnapshot) -> list[JsonValue]:
    """States counted per domain; an entity the mirror holds no state for counts as unknown.

    A group is left out where a member of its own kind is counted: three lamps in one are three.
    """
    counts: dict[str, Counter[str]] = {}
    there = {entity.entity_id: entity.domain for entity in entities}
    for entity in entities:
        members = snapshot.members_of(entity.entity_id) or ()
        if any(there.get(EntityId(member)) == entity.domain for member in members):
            continue
        seen = state_text(snapshot.state(entity.entity_id)) or "unknown"
        counts.setdefault(entity.domain, Counter())[_counted_as(seen)] += 1
    return [
        {"domain": domain, "counts": dict(sorted(states.items()))}
        for domain, states in sorted(counts.items())
    ]


_ISO_TIME = re.compile(r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d.*)?|\d\d:\d\d(:\d\d.*)?")


def _counted_as(state: str) -> str:
    """The heading a state is counted under: hardly any two readings, or moments, are the same."""
    try:
        return "a number" if math.isfinite(float(state)) else state
    except ValueError:
        return "a time" if _ISO_TIME.fullmatch(state) else state


def statistics_rows(
    entities: Sequence[Entity],
    summaries: Sequence[NumericSummary],
    snapshot: HouseSnapshot,
    said: Said,
) -> list[JsonValue]:
    """One row per entity; an entity the recorder holds no numbers for has null figures."""
    found = {summary.entity_id: summary for summary in summaries}
    rows: list[JsonValue] = []
    for entity in entities:
        numbers = found.get(entity.entity_id)
        low, high, mean = (
            (numbers.minimum, numbers.maximum, numbers.mean) if numbers else (None, None, None)
        )
        unit = (numbers.unit if numbers else None) or _unit_of(snapshot.state(entity.entity_id))
        row = _named(entity) | {"min": low, "max": high, "mean": mean}
        row = row if unit is None else row | {"unit": unit}
        figures = {"min": low, "max": high, "mean": mean}
        words = {name: said.forms.quantity(value, unit) for name, value in figures.items()}
        rows.append(with_spoken(row, words))
    return rows


def last_changed_rows(
    entities: Sequence[Entity],
    samples: Sequence[StateSample],
    window: RecorderWindow,
    snapshot: HouseSnapshot,
    said: Said,
) -> list[JsonValue]:
    """When each entity came into the state it has; `samples` is empty where nobody could ask."""
    rows: list[JsonValue] = []
    for entity in entities:
        held = snapshot.state(entity.entity_id)
        row = _named(entity) | {"state": state_text(held)}
        own = _rows_of(entity, samples, held)
        entered = _Entry() if held is None else _last_became(held.state, own, window, held)
        rows.append(_with_entry(row, "last_changed", entered, said))
    return rows


def history_rows(
    query: ReadQuery,
    entities: Sequence[Entity],
    samples: Sequence[StateSample],
    window: RecorderWindow,
    snapshot: HouseSnapshot,
    said: Said,
) -> list[JsonValue]:
    """The rows of `when_was` and of `how_long_on`, each from its entity's own samples."""
    wanted = query.state or DEFAULT_STATE
    rows: list[JsonValue] = []
    for entity in entities:
        held = snapshot.state(entity.entity_id)
        own = _rows_of(entity, samples, held)
        row = _named(entity) | {"state": wanted}
        others = _never_on(own) if query.state is None else None
        if others is not None:
            rows.append(row | {"states": others})
        elif query.kind is QueryKind.WHEN_WAS:
            entered = _last_became(wanted, own, window, held)
            rows.append(_with_entry(row, "at", entered, said))
        else:
            row["seconds"] = seconds = _seconds_in(wanted, own, window)
            rows.append(with_spoken(row, {"seconds": said.forms.duration(seconds)}))
    return rows


def _rows_of(
    entity: Entity, samples: Sequence[StateSample], held: EntityState | None
) -> list[StateSample]:
    """One entity's rows, oldest first: the recorder's, then the state the mirror holds.

    The recorder is written some seconds late, and not at all for an entity it leaves out. What
    the mirror saw after the last row is one row more.
    """
    own = [sample for sample in samples if sample.entity_id == entity.entity_id]
    if held is not None and (not own or held.last_changed > own[-1].at):
        own.append(StateSample(held.entity_id, held.state, held.last_changed))
    return own


_DROPPED_OUT = frozenset({"unavailable", "unknown"})
"""No states of a lamp: its radio is gone, or the integration that knows it is starting."""


_MOST_STATES = 8
_STATE_NAME = re.compile(r"[^\W\d]\w{0,31}")
"""A state that can be asked for by name. A reading is none, and several words are somebody's."""


def _never_on(rows: Sequence[StateSample]) -> list[JsonValue] | None:
    """The states there were, of an entity asked about `on` that seems to have no such state.

    A thermostat is `heat` or `auto`, a player `playing`: "on for no time at all" would be wrong of
    either. None where it was `on`, or nothing but `off`, as a lamp nobody lit: that is an answer.
    """
    seen = {row.state for row in rows} - _DROPPED_OUT
    if DEFAULT_STATE in seen or seen <= {"off"}:
        return None
    names = [state for state in sorted(seen) if _STATE_NAME.fullmatch(state)]
    return [*names[:_MOST_STATES]]


@dataclass(frozen=True, slots=True)
class _Entry:
    """When a state was last entered: `at`, or `before` the period, at a moment nobody knows."""

    at: datetime | None = None
    before: bool = False


def _with_entry(
    row: dict[str, JsonValue], name: str, entry: _Entry, said: Said
) -> dict[str, JsonValue]:
    """`row` with the moment under `name`, its words, and `before_period` where there is none."""
    row[name] = None if entry.at is None else entry.at.isoformat()
    if entry.before:
        row["before_period"] = True
    return with_spoken(row, {name: said.moment(entry.at)})


def _last_became(
    wanted: str, rows: Sequence[StateSample], window: RecorderWindow, held: EntityState | None
) -> _Entry:
    """When the entity most recently ENTERED `wanted`.

    A dropout is skipped: back from `unavailable` in the state it left, a lamp did not come on. A
    row at the start of the period is the state CARRIED INTO it, never an entry: that was before
    the period, at the moment the mirror has when nothing at all was written since.
    """
    steady = [row for row in rows if row.state == wanted or row.state not in _DROPPED_OUT]
    entered = None
    previous = None
    for row in steady:
        if row.at > window.start and row.state == wanted != previous:
            entered = row.at
        previous = row.state
    if entered is not None or not steady or steady[0].state != wanted:
        return _Entry(entered)
    if held is not None and held.state == wanted and held.last_changed <= window.start:
        return _Entry(held.last_changed)
    return _Entry(before=True)


def _seconds_in(wanted: str, samples: Sequence[StateSample], window: RecorderWindow) -> int:
    """Whole seconds of the period spent in `wanted`. A truncated reply makes it a lower bound.

    What came before a reply's first row is not counted.
    """
    ends = [*(sample.at for sample in samples[1:]), window.end]
    spent = sum(
        (max(until, window.start) - max(sample.at, window.start)).total_seconds()
        for sample, until in zip(samples, ends, strict=False)  # no row at all: nothing to pair
        if sample.state == wanted
    )
    return max(0, round(spent))  # never negative, whatever Home Assistant's clock says

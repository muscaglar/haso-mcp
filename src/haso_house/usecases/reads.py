"""`find`, `query` and the four context documents: everything a voice client may READ.

Deny by default, filter first: `PolicyDecider.readable` alone decides what a caller may read, and
it runs BEFORE anything is searched, counted or fetched. A row that holds a reading, a moment or a
duration gets its words beside it (`spoken`), and keeps every value as it was.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Awaitable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from haso_house.domain import (
    DEFAULT_RECORDER_ROWS,
    MAX_QUERY_ENTITIES,
    AreaId,
    CallContext,
    Client,
    ContextDocument,
    Entity,
    EntityId,
    EntityState,
    EntryPoint,
    FindRequest,
    HouseSnapshot,
    JsonValue,
    NumericSummary,
    QueryKind,
    ReadQuery,
    ReasonCode,
    RecorderWindow,
    SpokenForms,
    StateSample,
    ToolEnvelope,
    with_spoken,
)
from haso_house.ports import (
    CallGuard,
    Clock,
    HouseError,
    HouseNotSyncedError,
    HouseView,
    LogEvent,
    PolicyDecider,
    ReadSource,
    RecorderReader,
    ResourceRefusedError,
    TargetLookup,
    Telemetry,
    wait_at_most,
)
from haso_house.usecases.vocabulary import Vocabulary

RECORDER_WAIT_S = 6.0
"""Longest a voice read waits for the recorder: its own read, and one that was queued ahead."""

DEFAULT_STATE = "on"
"""The state `when_was` and `how_long_on` ask about when the caller names none."""

_MIRROR_KINDS = frozenset({QueryKind.STATE, QueryKind.LAST_CHANGED, QueryKind.SUMMARY})
_NO_AREA = "No area"


class ReadService:
    """Implements `ReadUseCase`: searches, questions and context documents, readable ones only."""

    def __init__(
        self,
        guard: CallGuard,
        house: HouseView,
        lookup: TargetLookup,
        policy: PolicyDecider,
        recorder: RecorderReader,
        clock: Clock,
        telemetry: Telemetry,
        *,
        persona: str,
        quirks: str,
        vocabulary: Vocabulary,
        spoken: SpokenForms,
    ) -> None:
        """`spoken` words the readings, moments and durations of a row; `SPOKEN_OFF` none."""
        self._guard = guard
        self._house = house
        self._lookup = lookup
        self._policy = policy
        self._recorder = recorder
        self._clock = clock
        self._telemetry = telemetry
        self._texts = {ContextDocument.PERSONA: persona, ContextDocument.QUIRKS: quirks}
        self._vocabulary = vocabulary
        self._spoken = spoken

    async def find(self, ctx: CallContext, request: FindRequest) -> ToolEnvelope:
        """Search for entities the caller may read. Nothing else is searched or counted."""
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.FIND)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = self._found(ctx.client, request)
        return await self._guard.conclude(ctx, envelope, started)

    async def query(self, ctx: CallContext, query: ReadQuery) -> ToolEnvelope:
        """Answer one question about state or history, for entities the caller may read."""
        ctx = replace(ctx, tool=EntryPoint.QUERY)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = await self._answered(ctx.client, query)
        return await self._guard.conclude(ctx, envelope, started)

    async def context_document(self, ctx: CallContext, document: ContextDocument) -> str:
        """Return the text of a context resource; the read is concluded whether served or not.

        Raises:
            ResourceRefusedError: Admission refused the read, or the house map or the vocabulary
                was asked for while the mirror is unsynced (`house_not_synced`).
        """
        ctx = replace(ctx, tool=EntryPoint.RESOURCE_CONTEXT)
        started = self._clock.monotonic()
        refusal = self._guard.admit(ctx)
        served = self._document(ctx.client, document) if refusal is None else refusal
        if isinstance(served, ToolEnvelope):
            await self._guard.conclude(ctx, served, started)
            # It always carries its reason; should one ever not, the read stays refused.
            raise ResourceRefusedError(served.reason or ReasonCode.SCOPE_MISSING)
        await self._guard.conclude(ctx, ToolEnvelope.ok(), started)
        return served

    def _found(self, client: Client, request: FindRequest) -> ToolEnvelope:
        snapshot = self._snapshot()
        if snapshot is None:
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        # FILTER FIRST: the lookup never sees an entity the caller may not read.
        readable = self._policy.readable(client, _by_id(snapshot.entities.values()), snapshot)
        result = self._lookup.find(request, client, readable, snapshot)
        self._log(len(result.hits), ReadSource.MIRROR)
        # Nothing found is an ANSWER, with no words: the model searches again or says so itself. A
        # `no_match` would be spoken at once, before the model's own answer (a node speaks a `say`).
        said = _Said(self._spoken, self._clock.now())
        listed: list[JsonValue] = [_listing(entity, snapshot, said) for entity in result.hits]
        detail = {"entities": listed, "total": result.total, "truncated": result.truncated}
        return ToolEnvelope.ok(detail=detail | _mark(result.hits, snapshot))

    async def _answered(self, client: Client, query: ReadQuery) -> ToolEnvelope:
        snapshot = self._snapshot()
        if snapshot is None:
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        named = self._asked_about(client, query, snapshot)
        entities = self._policy.readable(client, named, snapshot)
        if query.targets.entity_ids and len(entities) != len(named):
            # NO ORACLE: an id the caller NAMED but may not read ends the call exactly as an id
            # that does not exist does (the resolver answers that one with no entities at all).
            entities = ()
        if not entities:
            self._log(0, ReadSource.MIRROR, query.kind)
            return ToolEnvelope.because(ReasonCode.NO_MATCH)
        # BOUNDED FAN-OUT: a description ("*", a big room) can match hundreds of entities, and a
        # week of history for all of them could take the one Home Assistant connection down.
        cut = query.kind is not QueryKind.SUMMARY and len(entities) > MAX_QUERY_ENTITIES
        entities = entities[:MAX_QUERY_ENTITIES] if cut else entities
        said = _Said(self._spoken, self._clock.now())
        mark: dict[str, JsonValue] = {}
        if query.kind in _MIRROR_KINDS:  # the others answer figures, and the state that was asked
            if query.kind is QueryKind.LAST_CHANGED:
                rows, full = await self._last_changes(query, entities, snapshot, said)
                cut = cut or full
            else:
                self._log(len(entities), ReadSource.MIRROR, query.kind)
                rows = _mirror_rows(query.kind, entities, snapshot, said)
            mark = _mark(entities, snapshot)
        else:
            reply = await self._from_recorder(query, entities, snapshot, said)
            if reply is None:
                return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
            rows, cut = reply[0], cut or reply[1]
        detail: dict[str, JsonValue] = {"kind": query.kind.value, "rows": rows} | mark
        return ToolEnvelope.ok(detail=detail | {"truncated": True} if cut else detail)

    def _asked_about(
        self, client: Client, query: ReadQuery, snapshot: HouseSnapshot
    ) -> tuple[Entity, ...]:
        """Every entity the question is about, before any permission is applied."""
        if not query.targets.is_empty:
            return self._lookup.resolve(query.targets, client, snapshot).entities
        # No target at all is the caller's own room. It comes from the KEY and is looked up by
        # id: handed to the lookup as words, an area id could be the NAME of another room.
        return () if client.area is None else snapshot.entities_in(client.area)

    async def _last_changes(
        self, query: ReadQuery, entities: Sequence[Entity], snapshot: HouseSnapshot, said: _Said
    ) -> tuple[list[JsonValue], bool]:
        """When each entity came into the state it has, and whether the recorder's reply was full.

        The mirror knows when that state was last WRITTEN, and a lamp back from a dropout is
        written `on` once more. So the recorder is asked about what was written in the period.
        Where it cannot be read, the mirror's moment is the answer.
        """
        start = said.now - timedelta(hours=query.period_hours)
        states = (snapshot.state(entity.entity_id) for entity in entities)
        written = tuple(held.entity_id for held in states if held and held.last_changed > start)
        window = RecorderWindow(written or _ids(entities), start, said.now, DEFAULT_RECORDER_ROWS)
        samples: Sequence[StateSample] = ()
        if written:
            with contextlib.suppress(HouseError, TimeoutError):
                samples = await self._bounded(self._recorder.history(window))
        source = ReadSource.HISTORY if samples else ReadSource.MIRROR
        self._log(len(entities), source, query.kind)
        rows: list[JsonValue] = []
        for entity in entities:
            held = snapshot.state(entity.entity_id)
            row = _named(entity) | {"state": _state_text(held)}
            own = _rows_of(entity, samples, held)
            entered = _Entry() if held is None else _last_became(held.state, own, window, held)
            rows.append(_with_entry(row, "last_changed", entered, said))
        return rows, len(samples) >= window.max_rows

    async def _from_recorder(
        self, query: ReadQuery, entities: Sequence[Entity], snapshot: HouseSnapshot, said: _Said
    ) -> tuple[list[JsonValue], bool] | None:
        """The rows, and whether the recorder's reply was full; None when it failed or hung."""
        now = said.now
        start = now - timedelta(hours=query.period_hours)
        window = RecorderWindow(_ids(entities), start, now, DEFAULT_RECORDER_ROWS)
        try:
            if query.kind is QueryKind.MIN_MAX_AVG:
                summaries = await self._bounded(self._recorder.statistics(window))
                rows, got = _statistics_rows(entities, summaries, snapshot, said), len(summaries)
                source = ReadSource.STATISTICS
            else:
                samples = await self._bounded(self._recorder.history(window))
                rows = _history_rows(query, entities, samples, window, snapshot, said)
                got = len(samples)
                source = ReadSource.HISTORY
        except (HouseError, TimeoutError):
            return None
        self._log(len(entities), source, query.kind)
        # The recorder keeps the NEWEST rows, so a full reply may have lost the oldest ones.
        return rows, got >= window.max_rows

    def _document(self, client: Client, document: ContextDocument) -> str | ToolEnvelope:
        """The text of `document`, or the envelope that says why it cannot be served."""
        written = self._texts.get(document)
        if written is not None:
            return written
        snapshot = self._snapshot()
        if snapshot is None:
            # No placeholder text: it would look like a good read and be quoted to a model as
            # the map, or clear the names a node spells by. A read that fails is left out by
            # the node, and read again later.
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        readable = self._policy.readable(client, _by_id(snapshot.entities.values()), snapshot)
        self._log(len(readable), ReadSource.MIRROR)
        if document is ContextDocument.VOCABULARY:
            return self._vocabulary.text(client, readable, snapshot)  # never waits for the trail
        return _house_map(client, readable, snapshot)

    def _snapshot(self) -> HouseSnapshot | None:
        try:
            return self._house.snapshot()
        except HouseNotSyncedError:
            return None

    async def _bounded[ReplyT](self, read: Awaitable[ReplyT]) -> ReplyT:
        return await wait_at_most(self._clock, read, RECORDER_WAIT_S)

    def _log(self, entities: int, source: ReadSource, kind: QueryKind | None = None) -> None:
        # Counts and closed enums only: never an entity id, a name or the words of a search.
        self._telemetry.event(LogEvent.READS_ANSWERED, kind=kind, entities=entities, source=source)


# Pure functions from here on: no port, no clock, no permission. Entities are already readable.


@dataclass(frozen=True, slots=True)
class _Said:
    """The spoken forms in force, and the moment of the call that "today" is said from."""

    forms: SpokenForms
    now: datetime

    def reading(self, state: EntityState | None) -> str | None:
        return None if state is None else self.forms.reading(state.state, _unit_of(state), self.now)

    def moment(self, at: datetime | None) -> str | None:
        return self.forms.moment(at, self.now)


def _ids(entities: Iterable[Entity]) -> tuple[EntityId, ...]:
    return tuple(entity.entity_id for entity in entities)


def _by_id(entities: Iterable[Entity]) -> tuple[Entity, ...]:
    return tuple(sorted(entities, key=lambda entity: entity.entity_id))


def _area_name(area_id: AreaId | None, snapshot: HouseSnapshot) -> str | None:
    if area_id is None:
        return None
    area = snapshot.areas.get(area_id)
    return str(area_id) if area is None else area.name


def _named(entity: Entity) -> dict[str, JsonValue]:
    return {"entity_id": entity.entity_id, "name": entity.name}


def _state_text(state: EntityState | None) -> str | None:
    return None if state is None else state.state


def _mark(entities: Iterable[Entity], snapshot: HouseSnapshot) -> dict[str, JsonValue]:
    """`"untrusted": true` when the state of one of `entities` is words, and else nothing.

    A state of Home Assistant's own is one token (`not_home`) or a date and a time. Several words
    are somebody's: a stream's title, a parcel notice, or a sentence that is meant for the model.
    The mark tells the caller, and taints nothing here.
    """
    states = (_state_text(snapshot.state(entity.entity_id)) or "" for entity in entities)
    words = any(len(state.split()) > 1 and any(map(str.isalpha, state)) for state in states)
    return {"untrusted": True} if words else {}


def _unit_of(state: EntityState | None) -> str | None:
    unit = None if state is None else state.attributes.get("unit_of_measurement")
    return unit if isinstance(unit, str) else None


def _listing(entity: Entity, snapshot: HouseSnapshot, said: _Said) -> dict[str, JsonValue]:
    area = _area_name(entity.area_id, snapshot)
    held = snapshot.state(entity.entity_id)
    row = _named(entity) | {"area": area, "domain": entity.domain, "state": _state_text(held)}
    return with_spoken(row, {"state": said.reading(held)})


def _mirror_rows(
    kind: QueryKind, entities: Sequence[Entity], snapshot: HouseSnapshot, said: _Said
) -> list[JsonValue]:
    if kind is QueryKind.SUMMARY:
        return _summary_rows(entities, snapshot)
    rows: list[JsonValue] = []
    for entity in entities:
        state = snapshot.state(entity.entity_id)
        row = _named(entity) | {"state": _state_text(state)}
        if (unit := _unit_of(state)) is not None:
            row["unit"] = unit
        rows.append(with_spoken(row, {"state": said.reading(state)}))
    return rows


def _summary_rows(entities: Sequence[Entity], snapshot: HouseSnapshot) -> list[JsonValue]:
    """States counted per domain; an entity the mirror holds no state for counts as unknown."""
    counts: dict[str, Counter[str]] = {}
    for entity in entities:
        seen = _state_text(snapshot.state(entity.entity_id)) or "unknown"
        counts.setdefault(entity.domain, Counter())[seen] += 1
    return [
        {"domain": domain, "counts": dict(sorted(states.items()))}
        for domain, states in sorted(counts.items())
    ]


def _statistics_rows(
    entities: Sequence[Entity],
    summaries: Sequence[NumericSummary],
    snapshot: HouseSnapshot,
    said: _Said,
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


def _history_rows(
    query: ReadQuery,
    entities: Sequence[Entity],
    samples: Sequence[StateSample],
    window: RecorderWindow,
    snapshot: HouseSnapshot,
    said: _Said,
) -> list[JsonValue]:
    wanted = query.state or DEFAULT_STATE
    rows: list[JsonValue] = []
    for entity in entities:
        held = snapshot.state(entity.entity_id)
        own = _rows_of(entity, samples, held)
        row = _named(entity) | {"state": wanted}
        if query.kind is QueryKind.WHEN_WAS:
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


@dataclass(frozen=True, slots=True)
class _Entry:
    """When a state was last entered: `at`, or `before` the period, at a moment nobody knows."""

    at: datetime | None = None
    before: bool = False


def _with_entry(
    row: dict[str, JsonValue], name: str, entry: _Entry, said: _Said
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


def _house_map(client: Client, readable: Sequence[Entity], snapshot: HouseSnapshot) -> str:
    """The caller's own area (from its KEY), then every readable entity grouped by area."""
    own = _area_name(client.area, snapshot) or _NO_AREA
    rooms: dict[str, list[str]] = {}
    for entity in readable:
        room = _area_name(entity.area_id, snapshot) or _NO_AREA
        rooms.setdefault(room, []).append(f"- {entity.entity_id}: {entity.name}")
    lines = [f"Your area: {own}", "Entities you may read, by area:"]
    for room in sorted(rooms, key=lambda name: (name != own, name == _NO_AREA, name)):
        lines += [f"{room}:", *rooms[room]]
    return "\n".join(lines)

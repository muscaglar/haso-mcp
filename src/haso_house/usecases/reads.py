"""`find`, `query` and the three context documents: everything a voice client may READ.

Deny by default, filter first. What a caller may read is decided by `PolicyDecider.readable` and
by nothing else, and that filter runs BEFORE anything is searched, counted or fetched. `find`
hands the lookup only readable entities, so an unreadable match can neither push a readable one
out nor show up in `total`. `query` drops what it may not read before it looks at a state or at
the recorder, and an id the caller NAMED but may not read ends the call exactly as an id that
does not exist does. A question that names nothing is about the caller's own room, from its key.
One answer lists at most `MAX_QUERY_ENTITIES` entities and says so when that cut something.
`state`, `last_changed` and `summary` come from the mirror and never touch the recorder;
`when_was` and `how_long_on` read history; `min_max_avg` reads statistics. Every call, a
resource read included, is admitted and concluded through the call guard.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Iterable, Sequence
from dataclasses import replace
from datetime import timedelta

from haso_house.clock import wait_at_most
from haso_house.domain.clients import Client
from haso_house.domain.context import CallContext
from haso_house.domain.entities import Entity, EntityState
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import AreaId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.readings import (
    DEFAULT_RECORDER_ROWS,
    MAX_QUERY_ENTITIES,
    NumericSummary,
    QueryKind,
    ReadQuery,
    RecorderWindow,
    StateSample,
)
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.resolution import FindRequest
from haso_house.domain.resources import ContextDocument
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import (
    HouseNotSyncedError,
    HouseView,
    PolicyDecider,
    TargetLookup,
)
from haso_house.ports.admission import CallGuard
from haso_house.ports.application import ResourceRefusedError
from haso_house.ports.clock import Clock
from haso_house.ports.ha_link import HouseError
from haso_house.ports.ha_roles import RecorderReader
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import ReadSource

RECORDER_WAIT_S = 6.0
"""Longest a voice read waits for the recorder: its own read, and one that was queued ahead."""

DEFAULT_STATE = "on"
"""The state `when_was` and `how_long_on` ask about when the caller names none."""

_MIRROR_KINDS = frozenset({QueryKind.STATE, QueryKind.LAST_CHANGED, QueryKind.SUMMARY})
_NO_AREA = "No area"


class ReadService:
    """Implements `ReadUseCase`: searches, questions and context documents, readable ones only."""

    def __init__(  # noqa: PLR0917  (seven collaborators, passed in as the composition root has them)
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
    ) -> None:
        """Compose the service.

        Args:
            guard: Admits and concludes every call, resource reads included.
            house: Where the ONE snapshot of a call comes from.
            lookup: Searches and resolves. It applies no permission; `policy.readable` does.
            policy: The only judge of what a client may read.
            recorder: History and statistics. Slow, so every wait for it is bounded here.
            clock: The end of a recorder window, and the bound on the wait for the recorder.
            telemetry: Where `reads.answered` goes.
            persona: The owner-written text of `house://persona`.
            quirks: The owner-written text of `house://quirks`, served like the persona.
        """
        self._guard = guard
        self._house = house
        self._lookup = lookup
        self._policy = policy
        self._recorder = recorder
        self._clock = clock
        self._telemetry = telemetry
        self._texts = {ContextDocument.PERSONA: persona, ContextDocument.QUIRKS: quirks}

    async def find(self, ctx: CallContext, request: FindRequest) -> ToolEnvelope:
        """Search for entities the caller may read. Nothing else is searched or counted."""
        # Admitted and accounted for as the tool this IS, whatever an adapter wrote into `ctx`.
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
            ResourceRefusedError: Admission refused the read (scope, suspension, rate limit), or
                the house map was asked for while the mirror is unsynced (`house_not_synced`).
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
        readable = self._policy.readable(client, _by_id(snapshot.entities.values()))
        result = self._lookup.find(request, client, readable, snapshot)
        self._log(len(result.hits), ReadSource.MIRROR)
        if not result.hits:
            return ToolEnvelope.because(ReasonCode.NO_MATCH)
        listed: list[JsonValue] = [_listing(entity, snapshot) for entity in result.hits]
        detail = {"entities": listed, "total": result.total, "truncated": result.truncated}
        return ToolEnvelope.ok(detail=detail)

    async def _answered(self, client: Client, query: ReadQuery) -> ToolEnvelope:
        snapshot = self._snapshot()
        if snapshot is None:
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        named = self._asked_about(client, query, snapshot)
        entities = self._policy.readable(client, named)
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
        if query.kind in _MIRROR_KINDS:
            self._log(len(entities), ReadSource.MIRROR, query.kind)
            rows = _mirror_rows(query.kind, entities, snapshot)
        else:
            reply = await self._from_recorder(query, entities, snapshot)
            if reply is None:
                return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
            rows, cut = reply[0], cut or reply[1]
        detail: dict[str, JsonValue] = {"kind": query.kind.value, "rows": rows}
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

    async def _from_recorder(
        self, query: ReadQuery, entities: Sequence[Entity], snapshot: HouseSnapshot
    ) -> tuple[list[JsonValue], bool] | None:
        """The rows, and whether the recorder's reply was full; None when it failed or hung."""
        now = self._clock.now()
        ids = tuple(entity.entity_id for entity in entities)
        start = now - timedelta(hours=query.period_hours)
        window = RecorderWindow(ids, start, now, DEFAULT_RECORDER_ROWS)
        try:
            if query.kind is QueryKind.MIN_MAX_AVG:
                summaries = await self._bounded(self._recorder.statistics(window))
                rows, got = _statistics_rows(entities, summaries, snapshot), len(summaries)
                source = ReadSource.STATISTICS
            else:
                samples = await self._bounded(self._recorder.history(window))
                rows, got = _history_rows(query, entities, samples, window, snapshot), len(samples)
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
            # the map. A read that fails is left out by the node, and read again later.
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        readable = self._policy.readable(client, _by_id(snapshot.entities.values()))
        self._log(len(readable), ReadSource.MIRROR)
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


# Everything below is a pure function of a snapshot and a recorder reply: no port, no clock and
# no permission. The entities handed in have already passed `PolicyDecider.readable`.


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


def _unit_of(state: EntityState | None) -> str | None:
    unit = None if state is None else state.attributes.get("unit_of_measurement")
    return unit if isinstance(unit, str) else None


def _listing(entity: Entity, snapshot: HouseSnapshot) -> dict[str, JsonValue]:
    area = _area_name(entity.area_id, snapshot)
    state = _state_text(snapshot.state(entity.entity_id))
    return _named(entity) | {"area": area, "domain": entity.domain, "state": state}


def _mirror_rows(
    kind: QueryKind, entities: Sequence[Entity], snapshot: HouseSnapshot
) -> list[JsonValue]:
    if kind is QueryKind.SUMMARY:
        return _summary_rows(entities, snapshot)
    rows: list[JsonValue] = []
    for entity in entities:
        state = snapshot.state(entity.entity_id)
        row = _named(entity) | {"state": _state_text(state)}
        if kind is QueryKind.LAST_CHANGED:
            row["last_changed"] = None if state is None else state.last_changed.isoformat()
        elif (unit := _unit_of(state)) is not None:
            row["unit"] = unit
        rows.append(row)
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
    entities: Sequence[Entity], summaries: Sequence[NumericSummary], snapshot: HouseSnapshot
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
        rows.append(row if unit is None else row | {"unit": unit})
    return rows


def _history_rows(
    query: ReadQuery,
    entities: Sequence[Entity],
    samples: Sequence[StateSample],
    window: RecorderWindow,
    snapshot: HouseSnapshot,
) -> list[JsonValue]:
    wanted = query.state or DEFAULT_STATE
    rows: list[JsonValue] = []
    for entity in entities:
        own = [sample for sample in samples if sample.entity_id == entity.entity_id]
        held = snapshot.state(entity.entity_id)  # what the mirror holds for it right now
        row = _named(entity) | {"state": wanted}
        if query.kind is QueryKind.WHEN_WAS:
            row["at"] = _last_became(wanted, own, window, held)
        else:
            row["seconds"] = _seconds_in(wanted, own, window, held)
        rows.append(row)
    return rows


def _last_became(
    wanted: str, samples: Sequence[StateSample], window: RecorderWindow, held: EntityState | None
) -> str | None:
    """When the entity most recently ENTERED `wanted`; None when it did not in the period.

    A row at the start of the period is the state CARRIED INTO it (the recorder is asked for
    that row, and stamps it with the start), so it is never an entry. An entity that entered
    the state before the period and is still in it is answered by the mirror's `last_changed`.
    """
    entered = None
    previous = None
    for sample in samples:
        if sample.at > window.start and sample.state == wanted and previous != wanted:
            entered = sample.at
        previous = sample.state
    if entered is None and held is not None and held.state == wanted:
        entered = held.last_changed
    return None if entered is None else entered.isoformat()


def _seconds_in(
    wanted: str, samples: Sequence[StateSample], window: RecorderWindow, held: EntityState | None
) -> int:
    """Whole seconds of the period spent in `wanted`. A truncated reply makes it a lower bound.

    Each row holds until the next one, the last until the end of the period, and the row
    carried into the period counts from its start. Where a reply has no such row, what came
    before its first row is unknown and is not counted. With no row at all, the mirror's state
    and its `last_changed` are the only evidence, and are read as one such row.
    """
    if not samples and held is not None:
        samples = [StateSample(held.entity_id, held.state, held.last_changed)]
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

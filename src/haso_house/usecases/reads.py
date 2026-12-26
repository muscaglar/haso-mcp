"""`find`, `query` and the four context documents: everything a voice client may READ.

Deny by default, filter first: `PolicyDecider.readable` alone decides what a caller may read, and
it runs BEFORE anything is searched, counted or fetched. A row that holds a reading, a moment or a
duration gets its words beside it (`spoken`), and keeps every value as it was.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Sequence
from dataclasses import replace
from datetime import timedelta

from haso_house.domain import (
    DEFAULT_RECORDER_ROWS,
    MAX_QUERY_ENTITIES,
    CallContext,
    Client,
    ContextDocument,
    Entity,
    EntryPoint,
    FindRequest,
    HouseSnapshot,
    JsonValue,
    QueryKind,
    ReadQuery,
    ReasonCode,
    RecorderWindow,
    SpokenForms,
    StateSample,
    ToolEnvelope,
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
from haso_house.usecases.read_rows import (
    DEFAULT_STATE,
    Said,
    area_name,
    by_id,
    history_rows,
    ids_of,
    last_changed_rows,
    listing,
    mirror_rows,
    state_text,
    statistics_rows,
    untrusted_mark,
)
from haso_house.usecases.vocabulary import Vocabulary

RECORDER_WAIT_S = 6.0
"""Longest a voice read waits for the recorder: its own read, and one that was queued ahead."""

_MIRROR_KINDS = frozenset({QueryKind.STATE, QueryKind.LAST_CHANGED, QueryKind.SUMMARY})
_NOW = _MIRROR_KINDS - {QueryKind.SUMMARY}
"""The questions about the state a thing is in, which `state` and what is `on` can narrow."""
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
        readable = self._policy.readable(client, by_id(snapshot.entities.values()), snapshot)
        result = self._lookup.find(request, client, readable, snapshot)
        self._log(len(result.hits), ReadSource.MIRROR)
        # Nothing found is an ANSWER, with no words: the model searches again or says so itself. A
        # `no_match` would be spoken at once, before the model's own answer (a node speaks a `say`).
        said = Said(self._spoken, self._clock.now())
        listed: list[JsonValue] = [listing(entity, snapshot, said) for entity in result.hits]
        detail = {"entities": listed, "total": result.total, "truncated": result.truncated}
        return ToolEnvelope.ok(detail=detail | untrusted_mark(result.hits, snapshot))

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
        if query.kind in _NOW:
            entities = _worth_a_row(query, entities, snapshot)
        # BOUNDED FAN-OUT: a description ("*", a big room) can match hundreds of entities, and a
        # week of history for all of them could take the one Home Assistant connection down.
        total = {} if query.kind is QueryKind.SUMMARY else {"total": len(entities)}
        cut = query.kind is not QueryKind.SUMMARY and len(entities) > MAX_QUERY_ENTITIES
        entities = entities[:MAX_QUERY_ENTITIES] if cut else entities
        said = Said(self._spoken, self._clock.now())
        mark: dict[str, JsonValue] = {}
        if query.kind in _MIRROR_KINDS:  # the others answer figures, and the state that was asked
            if query.kind is QueryKind.LAST_CHANGED:
                rows, full = await self._last_changes(query, entities, snapshot, said)
                cut = cut or full
            else:
                self._log(len(entities), ReadSource.MIRROR, query.kind)
                rows = mirror_rows(query.kind, entities, snapshot, said)
            mark = untrusted_mark(entities, snapshot)
        else:
            reply = await self._from_recorder(query, entities, snapshot, said)
            if reply is None:
                return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
            rows, cut = reply[0], cut or reply[1]
        detail: dict[str, JsonValue] = {"kind": query.kind.value, "rows": rows} | total | mark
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
        self, query: ReadQuery, entities: Sequence[Entity], snapshot: HouseSnapshot, said: Said
    ) -> tuple[list[JsonValue], bool]:
        """When each entity came into the state it has, and whether the recorder's reply was full.

        The mirror knows when that state was last WRITTEN, and a lamp back from a dropout is
        written `on` once more. So the recorder is asked about what was written in the period.
        Where it cannot be read, the mirror's moment is the answer.
        """
        if not entities:
            self._log(0, ReadSource.MIRROR, query.kind)
            return [], False
        start = said.now - timedelta(hours=query.period_hours)
        states = (snapshot.state(entity.entity_id) for entity in entities)
        written = tuple(held.entity_id for held in states if held and held.last_changed > start)
        window = RecorderWindow(written or ids_of(entities), start, said.now, DEFAULT_RECORDER_ROWS)
        samples: Sequence[StateSample] = ()
        if written:
            with contextlib.suppress(HouseError, TimeoutError):
                samples = await self._bounded(self._recorder.history(window))
        source = ReadSource.HISTORY if samples else ReadSource.MIRROR
        self._log(len(entities), source, query.kind)
        rows = last_changed_rows(entities, samples, window, snapshot, said)
        return rows, len(samples) >= window.max_rows

    async def _from_recorder(
        self, query: ReadQuery, entities: Sequence[Entity], snapshot: HouseSnapshot, said: Said
    ) -> tuple[list[JsonValue], bool] | None:
        """The rows, and whether the recorder's reply was full; None when it failed or hung."""
        now = said.now
        start = now - timedelta(hours=query.period_hours)
        window = RecorderWindow(ids_of(entities), start, now, DEFAULT_RECORDER_ROWS)
        try:
            if query.kind is QueryKind.MIN_MAX_AVG:
                summaries = await self._bounded(self._recorder.statistics(window))
                rows, got = statistics_rows(entities, summaries, snapshot, said), len(summaries)
                source = ReadSource.STATISTICS
            else:
                samples = await self._bounded(self._recorder.history(window))
                rows = history_rows(query, entities, samples, window, snapshot, said)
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
        readable = self._policy.readable(client, by_id(snapshot.entities.values()), snapshot)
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


def _worth_a_row(
    query: ReadQuery, entities: tuple[Entity, ...], snapshot: HouseSnapshot
) -> tuple[Entity, ...]:
    """Which of `entities` the answer is about, in the order in which it is cut.

    "Which lights are on?" is about those that are, and an answer of the first eight by entity id
    may hold none. An entity NAMED by its id is answered whatever state it is in.
    """
    if query.targets.entity_ids:
        return entities
    if query.state is not None:
        return tuple(e for e in entities if state_text(snapshot.state(e.entity_id)) == query.state)
    if len(entities) <= MAX_QUERY_ENTITIES:
        return entities
    lit_first = sorted(
        entities, key=lambda e: state_text(snapshot.state(e.entity_id)) != DEFAULT_STATE
    )
    return tuple(lit_first)


def _house_map(client: Client, readable: Sequence[Entity], snapshot: HouseSnapshot) -> str:
    """The caller's own area (from its KEY), then every readable entity grouped by area."""
    own = area_name(client.area, snapshot) or _NO_AREA
    rooms: dict[str, list[str]] = {}
    for entity in readable:
        room = area_name(entity.area_id, snapshot) or _NO_AREA
        rooms.setdefault(room, []).append(f"- {entity.entity_id}: {entity.name}")
    lines = [f"Your area: {own}", "Entities you may read, by area:"]
    for room in sorted(rooms, key=lambda name: (name != own, name == _NO_AREA, name)):
        lines += [f"{room}:", *rooms[room]]
    return "\n".join(lines)

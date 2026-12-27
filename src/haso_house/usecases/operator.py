"""Operator diagnostics and `policy_explain`: read-only views for whoever maintains the house.

WHAT leaves the server is decided in `haso_house.usecases.redaction`; this module says when.
Neither service holds anything that could change the house.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta

from haso_house.domain import (
    MAX_RECORDER_ROWS,
    CallContext,
    Client,
    DecisionId,
    EntityAction,
    EntityId,
    EntryPoint,
    ExplainRequest,
    FastPathMiss,
    HistoryRequest,
    HouseSnapshot,
    InvalidValueError,
    ListingKind,
    ListingRequest,
    LogbookEntry,
    NamedRoutine,
    ProposedAction,
    ProposedWork,
    ReasonCode,
    RecorderWindow,
    ResolutionStatus,
    Routine,
    RoutineNames,
    RoutineRun,
    Scope,
    StateSample,
    TailRequest,
    ToolEnvelope,
    TurnClaims,
    door_refusal,
)
from haso_house.ports import (
    AuditReadError,
    AuditSink,
    CallGuard,
    ClientDirectory,
    Clock,
    DiagnosticsReader,
    HouseError,
    HouseNotSyncedError,
    HouseUnavailableError,
    HouseView,
    IdSource,
    LogEvent,
    PolicyExplainer,
    TargetLookup,
    Telemetry,
    UtterancePlanner,
    wait_at_most,
)
from haso_house.usecases.agent_scenes import SceneRuns, scene_run
from haso_house.usecases.muting import MutedVolumes
from haso_house.usecases.redaction import (
    Redactor,
    Row,
    carries_third_party_text,
    client_row,
    explanation_row,
    is_served,
    state_is_text,
)

READ_LIMIT_S = 20.0
"""Longest any one answer may take: the bound for a collaborator that never answers at all."""

SHAPING_BATCH = 25
"""Rows shaped without a pause. Masking is CPU work on the one event loop that also serves every
voice node, so a long reply gives way after each batch, where a time limit can stop it too."""

type _Served = Row | ToolEnvelope
"""What one read produced: the detail of an `ok` answer, or the answer that takes its place."""
type _Read = Callable[[Redactor], Awaitable[_Served]]
type _Question = tuple[ProposedWork, Row]
"""What policy is asked about: the work, and what the answer adds of how it was found (the intent
a sentence was recognised as, or the agent scene it named)."""


async def _guarded(
    guard: CallGuard, clock: Clock, ctx: CallContext, answer: Callable[[], Awaitable[ToolEnvelope]]
) -> ToolEnvelope:
    """Admit the call, answer it unless it was refused, and conclude it: once, on every path."""
    started = clock.monotonic()
    envelope = guard.admit(ctx)
    if envelope is None:
        envelope = await answer()
    return await guard.conclude(ctx, envelope, started)


def _unavailable(error: HouseError | TimeoutError, otherwise: ReasonCode) -> ToolEnvelope:
    """Say why the house could not serve a read. Home Assistant's own words are never passed on."""
    if isinstance(error, HouseNotSyncedError):
        return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
    if isinstance(error, HouseUnavailableError):
        return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
    return ToolEnvelope.because(otherwise)


class OperatorService:
    """Implements `OperatorUseCase`: six reads, each admitted, bounded, redacted and concluded."""

    def __init__(
        self,
        guard: CallGuard,
        house: HouseView,
        clients: ClientDirectory,
        diagnostics: DiagnosticsReader,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._guard = guard
        self._house = house
        self._clients = clients
        self._diagnostics = diagnostics
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry

    async def registry_list(self, ctx: CallContext, request: ListingRequest) -> ToolEnvelope:
        """List entities, areas or clients. `domain` narrows entities; `area` narrows all three."""
        return await self._serve(ctx, EntryPoint.REGISTRY_LIST, lambda r: self._listing(request, r))

    async def entity_get(self, ctx: CallContext, entity_id: EntityId) -> ToolEnvelope:
        """Describe one entity. One that records where somebody is, is described WITHOUT state."""
        return await self._serve(ctx, EntryPoint.ENTITY_GET, lambda r: self._entity(entity_id, r))

    async def history(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return the newest state changes of up to eight entities, marked as untrusted text."""
        read = self._diagnostics.history
        return await self._serve(
            ctx,
            EntryPoint.HISTORY,
            lambda r: self._recorded(request, read, lambda sample, _: r.history_row(sample)),
        )

    async def logbook(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return logbook lines of up to eight entities, marked as untrusted text."""
        read = self._diagnostics.logbook
        return await self._serve(
            ctx, EntryPoint.LOGBOOK, lambda r: self._recorded(request, read, r.logbook_row)
        )

    async def system_log(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        """Return the newest system log entries, marked as untrusted. Needs an admin token."""
        return await self._serve(ctx, EntryPoint.SYSTEM_LOG, lambda r: self._system_log(request, r))

    async def audit_tail(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        """Return the newest records of this server's own audit trail, marked as untrusted."""
        return await self._serve(ctx, EntryPoint.AUDIT_TAIL, lambda r: self._audit_tail(request, r))

    async def _serve(self, ctx: CallContext, tool: EntryPoint, read: _Read) -> ToolEnvelope:
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=tool)
        # From the KEY, like the client itself: no argument can ask for what people said.
        transcripts = ctx.client.has_scope(Scope.OPERATOR_TRANSCRIPTS)
        return await _guarded(
            self._guard, self._clock, ctx, lambda: self._answer(read, transcripts)
        )

    async def _answer(self, read: _Read, transcripts: bool) -> ToolEnvelope:
        redactor = Redactor(transcripts=transcripts)
        try:
            detail = await wait_at_most(self._clock, read(redactor), READ_LIMIT_S)
        except (HouseError, TimeoutError) as error:
            return _unavailable(error, ReasonCode.HISTORY_UNAVAILABLE)
        if isinstance(detail, ToolEnvelope):
            return detail
        # Counts only: what the rows say, and what was masked in them, is never logged. A
        # result without rows describes one thing.
        rows = detail.get("rows")
        count = len(rows) if isinstance(rows, list) else 1
        self._telemetry.event(
            LogEvent.OPERATOR_READ,
            rows=count,
            redacted=redactor.changed,
            transcripts=redactor.text_served,
        )
        return ToolEnvelope.ok(detail=detail)

    async def _rows[ItemT](self, items: Sequence[ItemT], row: Callable[[ItemT], Row]) -> list[Row]:
        """Shape `items` a batch at a time, giving way to the rest of the server in between."""
        rows: list[Row] = []
        for start in range(0, len(items), SHAPING_BATCH):
            if start:
                await self._clock.sleep(0)
            rows.extend(row(item) for item in items[start : start + SHAPING_BATCH])
        return rows

    async def _page[ItemT](
        self, found: Sequence[ItemT], limit: int, row: Callable[[ItemT], Row]
    ) -> Row:
        """Shape the first `limit` items only, and say how many there were."""
        rows = await self._rows(found[:limit], row)
        return {"rows": rows, "total": len(found), "truncated": len(found) > limit}

    async def _listing(self, request: ListingRequest, redactor: Redactor) -> Row:
        if request.kind is ListingKind.CLIENTS:
            # From the directory alone, so that a house that is down does not hide who has a key.
            clients = [c for c in self._clients.everyone() if request.area in (None, c.area)]
            return await self._page(clients, request.limit, client_row)
        snapshot = self._house.snapshot()
        named = None if request.area is None else snapshot.areas_called(request.area)
        if request.kind is ListingKind.AREAS:
            every = sorted(snapshot.areas.items())
            areas = [area for area_id, area in every if named is None or area_id in named]
            return await self._page(areas, request.limit, redactor.area_row)
        entities = [
            entity
            for _, entity in sorted(snapshot.entities.items())
            if request.domain in (None, entity.domain)
            and (named is None or entity.area_id in named)
        ]
        return await self._page(entities, request.limit, redactor.entity_row)

    async def _entity(self, entity_id: EntityId, redactor: Redactor) -> _Served:
        snapshot = self._house.snapshot()
        entity = snapshot.entity(entity_id)
        if entity is None:
            return ToolEnvelope.because(ReasonCode.NO_MATCH)
        detail: Row = {"entity": redactor.entity_row(entity)}
        state = snapshot.state(entity_id)
        # Where somebody is, is not an operator's business: the registry entry has to do.
        if state is not None and is_served(entity):
            detail["state"] = redactor.state_row(state)
            if carries_third_party_text(state.attributes) or state_is_text(state.state):
                detail["untrusted"] = True
        return detail

    async def _recorded[ItemT: (StateSample, LogbookEntry)](
        self,
        request: HistoryRequest,
        read: Callable[[RecorderWindow], Awaitable[tuple[ItemT, ...]]],
        row: Callable[[ItemT, HouseSnapshot], Row],
    ) -> _Served:
        """Read the recorder for `history` and `logbook`: at most a week, the newest 2000 rows."""
        snapshot = self._house.snapshot()
        asked = [snapshot.entity(entity_id) for entity_id in request.entity_ids]
        if any(entity is None for entity in asked):
            # FAIL CLOSED: what the mirror does not know (a removed phone's sensor) has no
            # platform to judge it by, and the recorder still holds its past.
            return ToolEnvelope.because(ReasonCode.NO_MATCH)
        # The request type refuses people and device trackers already. This check, and the one on
        # the rows that come back, are the ones that do not lean on it.
        if not all(is_served(entity) for entity in asked):
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        end = self._clock.now()
        start = end - timedelta(hours=request.period_hours)
        found = await read(RecorderWindow(request.entity_ids, start, end, MAX_RECORDER_ROWS))
        served = {None, *request.entity_ids}
        kept = [item for item in found if item.entity_id in served]
        rows = await self._rows(kept, lambda item: row(item, snapshot))
        # The recorder returns the NEWEST rows up to its cap, so a full reply may have lost some.
        # A state is as much somebody else's text as a logbook line is: both are marked.
        return {"rows": rows, "truncated": len(found) >= MAX_RECORDER_ROWS, "untrusted": True}

    async def _system_log(self, request: TailRequest, redactor: Redactor) -> Row:
        entries = await self._diagnostics.system_log()
        rows = await self._rows(entries[: request.limit], redactor.system_log_row)
        return {"rows": rows, "truncated": len(entries) > request.limit, "untrusted": True}

    async def _audit_tail(self, request: TailRequest, redactor: Redactor) -> _Served:
        try:
            records = await self._audit.tail(request.limit)
        except AuditReadError:
            # The message names a file, so it goes no further than this.
            return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
        # Always marked: session ids and what was said in a room are written by clients. What
        # was SAID is served only to a key with `operator:transcripts` (`Redactor.audit_row`).
        return {"rows": await self._rows(records, redactor.audit_row), "untrusted": True}


class ExplainService:
    """Implements `ExplainUseCase`: what WOULD happen if a named client asked. Nothing can run.

    No runner and no ledger is among its collaborators, so no code path from here reaches the house.
    """

    def __init__(
        self,
        guard: CallGuard,
        house: HouseView,
        clients: ClientDirectory,
        lookup: TargetLookup,
        planner: UtterancePlanner,
        explainer: PolicyExplainer,
        ids: IdSource,
        telemetry: Telemetry,
        clock: Clock,
        *,
        routines: Iterable[Routine] = (),
        scenes: SceneRuns | None = None,
        muted: MutedVolumes | None = None,
    ) -> None:
        """`routines` are policy.yaml's: a sentence that names one is explained as its run.

        `scenes` are the agent scenes, None when policy keeps none: a sentence that names one
        the client may see is explained as that scene's run, as the fast path plans it. `muted`
        is what the running server's `unmute` would set back; None knows no volume at all.
        """
        self._guard = guard
        self._house = house
        self._clients = clients
        self._lookup = lookup
        self._planner = planner
        self._explainer = explainer
        self._ids = ids
        self._telemetry = telemetry
        self._clock = clock
        self._names = RoutineNames.of(routines)
        self._scenes = scenes
        self._muted = muted

    async def explain(self, ctx: CallContext, request: ExplainRequest) -> ToolEnvelope:
        """Resolve or plan as the named client, then describe the decision. Evaluates only."""
        ctx = replace(ctx, tool=EntryPoint.POLICY_EXPLAIN)
        return await _guarded(self._guard, self._clock, ctx, lambda: self._explain(request))

    async def _explain(self, request: ExplainRequest) -> ToolEnvelope:
        client = self._clients.get(request.client_id)
        if client is None:
            return ToolEnvelope.because(ReasonCode.UNKNOWN_CLIENT)
        answer = await self._explain_for(client, request)
        named = self._names.anybodys(request.utterance or "")
        if named is None or client.may_run(named.routine.routine_id):
            return answer
        # The answer is what the client would get. WHY no routine ran, only the operator is told.
        told: Row = {**(answer.detail or {}), "routine_left_out": named.routine.routine_id}
        return replace(answer, detail=told)

    async def _explain_for(self, client: Client, request: ExplainRequest) -> ToolEnvelope:
        """Describe the decision on what `client` would ask for: an action, or a sentence."""
        # As on the fast path: a sentence that names a routine, whole, is its `run_routine`.
        named = self._names.named(request.utterance or "", client)
        tool = _explained_as(request, named)
        # Without it, the explanation for a stolen and suspended node would read "approved".
        # A rate limit is a matter of the moment and left out.
        admission = door_refusal(client, tool)
        decision_id = DecisionId(self._ids.new_id())
        with self._telemetry.bound(decision_id=decision_id):
            try:
                snapshot = self._house.snapshot()
                asking = self._question(request, client, snapshot, admission, named)
                question = await wait_at_most(self._clock, asking, READ_LIMIT_S)
            except (HouseError, TimeoutError) as error:
                return _unavailable(error, ReasonCode.HOUSE_UNAVAILABLE)
            except InvalidValueError:
                # A planner's own request types turned the sentence down. Never repeated back.
                return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
            if isinstance(question, ToolEnvelope):
                return question
            work, found = question
            # A clean turn that began with a wake word: the answer shows the tier, not a taint.
            claims = TurnClaims.attended(request.utterance or "")
            muted = self._muted
            volumes: Mapping[EntityId, float] = {} if muted is None else muted.to_set_back(snapshot)
            proposal = ProposedAction(
                decision_id, client, tool, claims, False, work, volumes_before_mute=volumes
            )
            explanation = self._explainer.explain(proposal, snapshot)
            verdicts = len(explanation.verdicts)
            self._telemetry.event(
                LogEvent.OPERATOR_READ, rows=verdicts, redacted=0, transcripts=False
            )
            detail = explanation_row(explanation, admission) | found
            if isinstance(work, RoutineRun):
                detail["routine"] = work.routine
                if work.minutes is not None:
                    detail["for_minutes"] = work.minutes
            return ToolEnvelope.ok(detail=detail)

    async def _question(
        self,
        request: ExplainRequest,
        client: Client,
        snapshot: HouseSnapshot,
        admission: ReasonCode | None,
        named: NamedRoutine | None,
    ) -> _Question | ToolEnvelope:
        """Resolve the action, or plan the sentence WITHOUT executing it, as `client` would."""
        if named is not None:  # named whole: nothing is planned for it, on the fast path either
            return RoutineRun(named.routine.routine_id, named.minutes), {}
        refused = None if admission is None else admission.value
        action = request.action
        if action is None:
            return await self._planned(request, client, snapshot, refused)
        targets, kind = action.targets, action.kind
        resolution = self._lookup.resolve(targets, client, snapshot, kind=kind)
        if resolution.status is not ResolutionStatus.MATCHED and client.routines is not None:
            # Not there for the client may be the script of a routine its own list leaves out:
            # looked up as for a client with no list, policy then gives the operator the reason.
            everything = replace(client, routines=None)
            resolution = self._lookup.resolve(targets, everything, snapshot, kind=kind)
        if resolution.status is ResolutionStatus.EMPTY_SELECTOR:
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        if resolution.status is not ResolutionStatus.MATCHED:
            unresolved: Row = {"resolution": resolution.status.value, "admission": refused}
            return ToolEnvelope.because(ReasonCode.NO_MATCH, detail=unresolved)
        written = frozenset(action.targets.entity_ids)
        work = EntityAction(
            action.kind, resolution.entities, action.value, action.unit, written, action.look
        )
        return work, {}

    async def _planned(
        self, request: ExplainRequest, client: Client, snapshot: HouseSnapshot, refused: str | None
    ) -> _Question | ToolEnvelope:
        """A sentence, as the fast path plans it: a scene it names, or what Home Assistant heard."""
        text = request.utterance or ""
        scenes = self._scenes
        spoken = None if scenes is None else scenes.spoken_on(text, client, snapshot)
        run = None if spoken is None else scene_run(spoken, snapshot)[0]
        if spoken is not None and run is not None:  # named whole: Home Assistant is not asked
            return run, {"scene": spoken.name}
        plan = await self._planner.plan(text, request.language, client, snapshot)
        if isinstance(plan, FastPathMiss):
            missed: Row = {"fast_path": plan.reason.value, "admission": refused}
            return ToolEnvelope.because(plan.reason, detail=missed)
        work = EntityAction(plan.kind, plan.entities, plan.value, plan.unit, look=plan.look)
        return work, {"intent": plan.intent}


def _explained_as(request: ExplainRequest, named: NamedRoutine | None) -> EntryPoint:
    """The tool whose call is explained: `run_routine` for a sentence that names a routine."""
    if named is not None:
        return EntryPoint.RUN_ROUTINE
    return EntryPoint.HANDLE_UTTERANCE if request.action is None else EntryPoint.ACT

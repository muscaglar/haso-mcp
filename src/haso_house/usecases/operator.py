"""Operator diagnostics and `policy_explain`: read-only views for whoever maintains the house.

`OperatorService` answers the six read tools. Policy does not filter what an operator sees (the
whole mirror is visible), so WHAT leaves the server is decided in one place,
`haso_house.usecases.redaction`, and this module only says when: admit, read within a time limit,
hand every row to a `Redactor` a batch at a time, report counts, conclude. `ExplainService`
answers `policy_explain`; it is a separate class on purpose, built from a port that can describe
a decision and never enact one. Neither service holds anything that could change the house,
neither can write, and neither raises for something that can be expected to go wrong.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import timedelta

from haso_house.clock import wait_at_most
from haso_house.domain.actions import MAX_UTTERANCE_LENGTH
from haso_house.domain.clients import Client
from haso_house.domain.context import CallContext
from haso_house.domain.decisions import EntityAction, ProposedAction
from haso_house.domain.diagnostics import (
    ExplainRequest,
    HistoryRequest,
    ListingKind,
    ListingRequest,
    TailRequest,
)
from haso_house.domain.entry_points import ENTRY_POINTS, EntryPoint, serves
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.errors import HasoError, InvalidValueError
from haso_house.domain.ids import DecisionId, EntityId
from haso_house.domain.readings import MAX_RECORDER_ROWS, LogbookEntry, RecorderWindow, StateSample
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathMiss
from haso_house.domain.resolution import ResolutionStatus
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.turn import TurnClaims
from haso_house.ports.actuation_path import (
    HouseNotSyncedError,
    HouseView,
    PolicyExplainer,
    TargetLookup,
    UtterancePlanner,
)
from haso_house.ports.admission import CallGuard
from haso_house.ports.client_state import ClientDirectory
from haso_house.ports.clock import Clock
from haso_house.ports.ha_link import HouseError, HouseUnavailableError
from haso_house.ports.ha_roles import DiagnosticsReader
from haso_house.ports.ids import IdSource
from haso_house.ports.stores import AuditSink
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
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
"""Longest any one answer may take. The house's readers have their own, shorter, budgets; this
bound is for a reader, a planner or an audit trail that never answers at all."""

SHAPING_BATCH = 25
"""Rows shaped without a pause. Masking keeps the processor busy on the one event loop that also
serves every voice node, so a long reply gives way after each batch, which is also where the
time limit, or a caller that hung up, can stop it."""

type _Served = Row | ToolEnvelope
"""What one read produced: the detail of an `ok` answer, or the answer that takes its place."""
type _Read = Callable[[Redactor], Awaitable[_Served]]
type _Question = tuple[EntityAction, str | None]
"""What policy is asked about: the work, and the intent a sentence was recognised as."""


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

    def __init__(  # noqa: PLR0917  (seven collaborators, passed in as the composition root has them)
        self,
        guard: CallGuard,
        house: HouseView,
        clients: ClientDirectory,
        diagnostics: DiagnosticsReader,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        """Compose the service from read-only ports. `audit` is only ever asked for its tail."""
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
        """Describe one entity. A person, a device tracker or a zone is described WITHOUT state."""
        return await self._serve(ctx, EntryPoint.ENTITY_GET, lambda r: self._entity(entity_id, r))

    async def history(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return the newest state changes of up to eight entities, marked as untrusted text."""
        read = self._diagnostics.history
        return await self._serve(
            ctx, EntryPoint.HISTORY, lambda r: self._recorded(request, read, r.history_row)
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
        # Admitted and audited as the tool this IS, whatever an adapter wrote into `ctx`.
        ctx = replace(ctx, tool=tool)
        return await _guarded(self._guard, self._clock, ctx, lambda: self._answer(read))

    async def _answer(self, read: _Read) -> ToolEnvelope:
        redactor = Redactor()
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
        self._telemetry.event(LogEvent.OPERATOR_READ, rows=count, redacted=redactor.changed)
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
        named = None if request.area is None else _areas_called(snapshot, request.area)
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
        if state is not None and is_served(entity_id):
            detail["state"] = redactor.state_row(state)
            if carries_third_party_text(state.attributes) or state_is_text(state.state):
                detail["untrusted"] = True
        return detail

    async def _recorded[ItemT: (StateSample, LogbookEntry)](
        self,
        request: HistoryRequest,
        read: Callable[[RecorderWindow], Awaitable[tuple[ItemT, ...]]],
        row: Callable[[ItemT], Row],
    ) -> _Served:
        """Read the recorder for `history` and `logbook`: at most a week, the newest 2000 rows."""
        # The request type refuses people and device trackers already. This check, and the one on
        # the rows that come back, are the ones that do not lean on it.
        if not all(is_served(entity_id) for entity_id in request.entity_ids):
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        end = self._clock.now()
        start = end - timedelta(hours=request.period_hours)
        found = await read(RecorderWindow(request.entity_ids, start, end, MAX_RECORDER_ROWS))
        rows = await self._rows([item for item in found if is_served(item.entity_id)], row)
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
        except HasoError:
            # The port names no error for a trail that cannot be read, and the durable log has
            # one of its own. Its message names a file, so it goes no further than this.
            return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
        # Always marked: session ids and what was said in a room are written by clients.
        return {"rows": await self._rows(records, redactor.audit_row), "untrusted": True}


class ExplainService:
    """Implements `ExplainUseCase`: what WOULD happen if a named client asked. Nothing can run.

    Everything it holds only reads or describes. There is no runner, no ledger and no caller of
    services among its collaborators, so no code path from here reaches the house.
    """

    def __init__(  # noqa: PLR0917  (nine collaborators, passed in as the composition root has them)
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
    ) -> None:
        """Compose the service. `clock` times the call and bounds the planner."""
        self._guard = guard
        self._house = house
        self._clients = clients
        self._lookup = lookup
        self._planner = planner
        self._explainer = explainer
        self._ids = ids
        self._telemetry = telemetry
        self._clock = clock

    async def explain(self, ctx: CallContext, request: ExplainRequest) -> ToolEnvelope:
        """Resolve or plan as the named client, then describe the decision. Evaluates only."""
        ctx = replace(ctx, tool=EntryPoint.POLICY_EXPLAIN)
        return await _guarded(self._guard, self._clock, ctx, lambda: self._explain(request))

    async def _explain(self, request: ExplainRequest) -> ToolEnvelope:
        text = request.utterance
        if text is not None and (not text.strip() or len(text) > MAX_UTTERANCE_LENGTH):
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        client = self._clients.get(request.client_id)
        if client is None:
            return ToolEnvelope.because(ReasonCode.UNKNOWN_CLIENT)
        tool = EntryPoint.HANDLE_UTTERANCE if request.action is None else EntryPoint.ACT
        admission = _admission(client, tool)
        decision_id = DecisionId(self._ids.new_id())
        with self._telemetry.bound(decision_id=decision_id):
            try:
                snapshot = self._house.snapshot()
                asking = self._question(request, client, snapshot, admission)
                question = await wait_at_most(self._clock, asking, READ_LIMIT_S)
            except (HouseError, TimeoutError) as error:
                return _unavailable(error, ReasonCode.HOUSE_UNAVAILABLE)
            except InvalidValueError:
                # A planner's own request types turned the sentence down. Never repeated back.
                return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
            if isinstance(question, ToolEnvelope):
                return question
            work, intent = question
            # A clean turn that began with a wake word: the answer shows the tier, not a taint.
            claims = TurnClaims.attended(text or "")
            proposal = ProposedAction(decision_id, client, tool, claims, False, work)
            explanation = self._explainer.explain(proposal, snapshot)
            verdicts = len(explanation.verdicts)
            self._telemetry.event(LogEvent.OPERATOR_READ, rows=verdicts, redacted=0)
            detail = explanation_row(explanation, admission)
            if intent is not None:
                detail["intent"] = intent
            return ToolEnvelope.ok(detail=detail)

    async def _question(
        self,
        request: ExplainRequest,
        client: Client,
        snapshot: HouseSnapshot,
        admission: ReasonCode | None,
    ) -> _Question | ToolEnvelope:
        """Resolve the action, or plan the sentence WITHOUT executing it, as `client` would."""
        refused = None if admission is None else admission.value
        action = request.action
        if action is None:
            text = request.utterance or ""
            plan = await self._planner.plan(text, request.language, client, snapshot)
            if isinstance(plan, FastPathMiss):
                missed: Row = {"fast_path": plan.reason.value, "admission": refused}
                return ToolEnvelope.because(plan.reason, detail=missed)
            return EntityAction(plan.kind, plan.entities, plan.value, plan.unit), plan.intent
        resolution = self._lookup.resolve(action.targets, client, snapshot)
        if resolution.status is ResolutionStatus.EMPTY_SELECTOR:
            return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        if resolution.status is not ResolutionStatus.MATCHED:
            unresolved: Row = {"resolution": resolution.status.value, "admission": refused}
            return ToolEnvelope.because(ReasonCode.NO_MATCH, detail=unresolved)
        named = frozenset(action.targets.entity_ids)
        work = EntityAction(action.kind, resolution.entities, action.value, action.unit, named)
        return work, None


def _admission(client: Client, tool: EntryPoint) -> ReasonCode | None:
    """The refusal `client` would meet at the door of `tool`, before policy is ever asked.

    Without it, the explanation for a stolen and suspended node would read "approved". Same
    table and same order as the call guard; a rate limit is a matter of the moment and left out.
    """
    spec = ENTRY_POINTS[tool]
    if client.suspended:
        return ReasonCode.CLIENT_SUSPENDED
    if not serves(spec.mount, client.kind) or not client.has_scope(spec.scope):
        return ReasonCode.SCOPE_MISSING
    return None


def _areas_called(snapshot: HouseSnapshot, text: str) -> frozenset[str]:
    """The ids of the areas a person could mean by `text`: an id, a name or an alias."""
    wanted = text.strip().lower()
    return frozenset(
        area.area_id
        for area in snapshot.areas.values()
        if wanted in {area.area_id.lower(), area.name.lower(), *(a.lower() for a in area.aliases)}
    )

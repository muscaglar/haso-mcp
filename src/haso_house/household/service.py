"""The household tools: `agenda`, `notes_search`, `notes_read` and `notes_append`.

Every call goes through one `HouseholdDesk`: admitted, the turn's claims folded into the taint
mirror, and concluded (audited). A successful READ taints the caller's session there and then,
because calendar titles and notes are third-party text, unless household.yaml says
`reads_taint: false`; a WRITE is refused once the session is tainted, by whatever tainted it, and
is asked about first for a client whose own `confirm` is `always` (`asking.py`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, tzinfo
from typing import Protocol
from zoneinfo import ZoneInfo

from haso_house.domain import (
    AgendaRange,
    AgendaWindow,
    CallContext,
    ClientId,
    ConfirmationRound,
    EntryPoint,
    EnvelopeStatus,
    JsonValue,
    NotesSearchRequest,
    ReasonCode,
    SpokenForms,
    TaintCause,
    ToolEnvelope,
    ToolOutcome,
    with_spoken,
)
from haso_house.household.asking import FIRST_ROUND, AskFirst, Write, note_question
from haso_house.household.calendar import CalendarSource
from haso_house.household.notes import NotesError, NotesStore
from haso_house.ports import (
    CallGuard,
    Clock,
    HouseError,
    HouseNotSyncedError,
    LogEvent,
    TaintLedger,
    Telemetry,
    wait_at_most,
)

NOTES_TIMEOUT_S = 5.0
"""How long a notes call waits for the store before it answers `history_unavailable`."""

_NOT_SAVED = "I couldn't save that right now."
_WEEK_DAYS = 7


class LastAction(Protocol):
    """What `undo` reverses for a client (`haso_house.usecases.UndoMemory`), as a write sees it."""

    def not_undoable(self, client_id: ClientId) -> None:
        """Make something that has no inverse the client's last action."""
        ...


class HouseholdDesk:
    """What every household call has in common: admit, watch the session's taint, conclude."""

    def __init__(
        self,
        guard: CallGuard,
        taint: TaintLedger,
        clock: Clock,
        telemetry: Telemetry,
        *,
        reads_taint: bool = True,
        asking: AskFirst | None = None,
        last_action: LastAction | None = None,
    ) -> None:
        """`reads_taint` is household.yaml's: False leaves a session as a read found it.

        Without `asking` nobody can be asked: a client that is asked first is then refused.
        `last_action` is told of every write that was done or may have been.
        """
        self._guard = guard
        self._taint = taint
        self._reads_taint = reads_taint
        self._asking = asking
        self._last_action = last_action
        self.clock = clock
        self.telemetry = telemetry

    async def serve(
        self,
        ctx: CallContext,
        tool: EntryPoint,
        work: Callable[[], Awaitable[ToolEnvelope]],
        *,
        text: str | None = None,
    ) -> ToolEnvelope:
        """Run the read `work` once admitted. One that succeeds taints, unless `reads_taint` is off.

        A read that could not taint, for want of a usable turn claim to name its session, is
        refused: third-party text with no session to mark, no later `act` could know it was read.
        """
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=tool)
        started = self.clock.monotonic()
        envelope = self._guard.admit(ctx)
        tainted: bool | None = None
        if envelope is None:
            client_id, session_id = ctx.client.client_id, ctx.claims.session_id
            tainted = self._taint.observe(client_id, ctx.claims)
            if self._reads_taint and session_id is None:
                envelope = ToolEnvelope.because(ReasonCode.TAINTED_SESSION)
            else:
                envelope = await work()
            read = envelope.status is EnvelopeStatus.OK
            if read and session_id is not None and self._reads_taint:
                self._taint.taint_session(client_id, session_id, TaintCause.HOUSEHOLD_READ)
        return await self._guard.conclude(ctx, envelope, started, tainted=tainted, text=text)

    async def write(
        self,
        ctx: CallContext,
        write: Write,
        work: Callable[[], Awaitable[ToolEnvelope]],
        confirmation: ConfirmationRound,
        *,
        text: str | None = None,
    ) -> ToolOutcome:
        """Run the write `work` once admitted, and once a client that is asked first said yes.

        It is refused in a session that is tainted by anything at all: a read, the client's
        claim, an announcement. That comes first: nobody is asked about a write that would not run.
        """
        ctx = replace(ctx, tool=write.tool)
        started = self.clock.monotonic()
        outcome: ToolOutcome | None = self._guard.admit(ctx, charge=not confirmation.is_retry)
        tainted: bool | None = None
        if outcome is None:
            tainted = self._taint.observe(ctx.client.client_id, ctx.claims)
            if tainted:
                outcome = ToolEnvelope.because(ReasonCode.TAINTED_SESSION)
            else:
                outcome = await self._settled(ctx, write, work, confirmation)
        envelope = outcome if isinstance(outcome, ToolEnvelope) else outcome.envelope
        written = envelope.status in (EnvelopeStatus.OK, EnvelopeStatus.PARTIAL)
        if written and self._last_action is not None:  # "undo that" is no older light now
            self._last_action.not_undoable(ctx.client.client_id)
        await self._guard.conclude(ctx, envelope, started, tainted=tainted, text=text)
        return outcome

    async def _settled(
        self,
        ctx: CallContext,
        write: Write,
        work: Callable[[], Awaitable[ToolEnvelope]],
        confirmation: ConfirmationRound,
    ) -> ToolOutcome:
        if self._asking is not None:
            return await self._asking.settle(ctx, write, work, confirmation)
        if confirmation.is_retry or ctx.client.asks_first(routine=False):
            return ToolEnvelope.because(ReasonCode.CONFIRMATION_UNSUPPORTED)
        return await work()


def agenda_window(span: AgendaRange, now: datetime, zone: ZoneInfo) -> AgendaWindow:
    """Whole days of the household's time zone: today, tomorrow, or seven days from today."""
    today = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today + timedelta(days=1) if span is AgendaRange.TOMORROW else today
    return AgendaWindow(
        start, start + timedelta(days=_WEEK_DAYS if span is AgendaRange.WEEK else 1)
    )


class AgendaService:
    """Implements `AgendaUseCase` over one `CalendarSource`. There are no calendar writes."""

    def __init__(
        self, desk: HouseholdDesk, calendar: CalendarSource, timezone: str, *, spoken: SpokenForms
    ) -> None:
        """`spoken` words when each event starts and ends, in the calendar's own `timezone`."""
        self._desk = desk
        self._calendar = calendar
        self._zone = ZoneInfo(timezone)
        self._spoken = spoken.in_zone(self._zone)

    async def agenda(self, ctx: CallContext, span: AgendaRange) -> ToolEnvelope:
        """Answer with start, end, all_day and a cut summary per event, and nothing else."""

        async def read() -> ToolEnvelope:
            now = self._desk.clock.now()
            window = agenda_window(span, now, self._zone)
            try:
                agenda = await self._calendar.events(window)
            except HouseNotSyncedError:
                return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
            except HouseError:
                return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
            self._desk.telemetry.event(
                LogEvent.HOUSEHOLD_AGENDA_READ,
                items=len(agenda.events),
                unresolved=agenda.unresolved,
            )
            listed: list[JsonValue] = [self._said(asdict(event), now) for event in agenda.events]
            # Said only when something is missing: a day with nothing on it is then not free.
            missing: dict[str, JsonValue] = {"truncated": True} if agenda.truncated else {}
            if agenda.unresolved:
                missing["unread_calendars"] = agenda.unresolved
            return ToolEnvelope.ok(
                detail={"untrusted": True, "range": span.value, "events": listed, **missing}
            )

        return await self._desk.serve(ctx, EntryPoint.AGENDA, read)

    def _said(self, event: dict[str, JsonValue], now: datetime) -> dict[str, JsonValue]:
        """The event with the words of its start and of its end.

        An all-day event's `end` is the day AFTER its last, as calendars keep it: said, it would
        be a day too late, so its LAST day is worded, and nothing when that is its first as well.
        """
        start, end = str(event["start"]), str(event["end"])
        words = {"start": self._spoken.when(start, now)}
        if not event["all_day"]:
            words["end"] = self._spoken.when(end, now)
        elif (last := _last_day(end)) is not None and last > start:
            words["end"] = self._spoken.when(last, now)
        return with_spoken(event, words)


def _last_day(end: str) -> str | None:
    """The day before an all-day event's `end`; None when that is no date."""
    try:
        return (date.fromisoformat(end) - timedelta(days=1)).isoformat()
    except (ValueError, OverflowError):
        return None


class NotesService:
    """Implements `NotesUseCase` over one `NotesStore`.

    File work runs in ONE thread of the service's own and is waited for `NOTES_TIMEOUT_S`, so a
    hung notes folder cannot use up the loop's shared thread pool, which the audit writer needs.
    An append that timed out may still land later.
    """

    def __init__(self, desk: HouseholdDesk, notes: NotesStore, zone: tzinfo | None = None) -> None:
        """`zone` is the household's: what is dictated is stamped with the time it hears there."""
        self._desk = desk
        self._notes = notes
        self._zone = zone
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="notes-store")

    async def _ask[ReplyT](self, work: Callable[..., ReplyT], *arguments: object) -> ReplyT:
        job = asyncio.get_running_loop().run_in_executor(self._worker, work, *arguments)
        return await wait_at_most(self._desk.clock, job, NOTES_TIMEOUT_S)

    async def notes_search(self, ctx: CallContext, request: NotesSearchRequest) -> ToolEnvelope:
        """Answer with ids, titles, provenance and the matching line; bodies are read one by one."""

        async def search() -> ToolEnvelope:
            found = await self._ask(self._notes.search, request.query, request.limit)
            self._desk.telemetry.event(
                LogEvent.HOUSEHOLD_NOTES_SEARCHED,
                items=len(found.hits),
                truncated=found.truncated,
                unreadable=found.unreadable,
            )
            # Said only when not everything was looked at: a miss may then be no miss.
            cut: dict[str, JsonValue] = {"truncated": True} if found.truncated else {}
            if found.more:  # what is listed is then not all there is
                cut["more"] = True
            if not found.hits:
                return ToolEnvelope.because(ReasonCode.NO_MATCH, detail=cut or None)
            listed: list[JsonValue] = [
                {"note_id": hit.note_id, "title": hit.title, "source": hit.source.value}
                | ({"line": hit.line} if hit.line else {})
                for hit in found.hits
            ]
            return ToolEnvelope.ok(detail={"untrusted": True, "notes": listed, **cut})

        return await self._desk.serve(
            ctx, EntryPoint.NOTES_SEARCH, _guarded(search), text=request.query
        )

    async def notes_read(self, ctx: CallContext, note_id: str) -> ToolEnvelope:
        """Answer with the note's cut body; an id the store refuses looks like one it never had."""

        async def read() -> ToolEnvelope:
            note = await self._ask(self._notes.read, note_id)
            if note is None:
                return ToolEnvelope.because(ReasonCode.NO_MATCH)
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_NOTES_READ, source=note.source)
            detail: dict[str, JsonValue] = {
                "untrusted": True,
                "note_id": note.note_id,
                "source": note.source.value,
                "body": note.body,
                "truncated": note.truncated,
            }
            return ToolEnvelope.ok(detail=detail)

        return await self._desk.serve(ctx, EntryPoint.NOTES_READ, _guarded(read), text=note_id)

    async def notes_append(
        self, ctx: CallContext, text: str, confirmation: ConfirmationRound = FIRST_ROUND
    ) -> ToolOutcome:
        """Add one line to the voice inbox, in an untainted session only."""

        async def append() -> ToolEnvelope:
            now = self._desk.clock.now()
            at = now if self._zone is None else now.astimezone(self._zone)
            await self._ask(self._notes.append, text, at)
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_NOTES_APPENDED)
            return ToolEnvelope.ok(say="Noted.")

        async def question() -> str:
            return note_question(text)

        write = Write(EntryPoint.NOTES_APPEND, {"text": text}, question)
        work = _guarded(append, say=_NOT_SAVED)
        return await self._desk.write(ctx, write, work, confirmation, text=text)


def _guarded(
    work: Callable[[], Awaitable[ToolEnvelope]], say: str | None = None
) -> Callable[[], Awaitable[ToolEnvelope]]:
    """`work`, with a notes store that fails or hangs answered `unavailable` instead of raising."""

    async def guarded() -> ToolEnvelope:
        try:
            return await work()
        except (NotesError, TimeoutError):
            return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE, say=say)

    return guarded

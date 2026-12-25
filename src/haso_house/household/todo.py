"""The to-do tools of the household mount: `todo_list`, `todo_add` and `todo_done`.

The lists are Home Assistant's own to-do entities, and ONLY the ones household.yaml names: a
caller picks one by the owner's word for it and never sees or sends an entity. Reads and writes
go through `TodoHa`, the household's own narrow path; nothing here reaches the executor.

This source has no port of its own: its double is the in-memory house behind a `FakeHaLink`. To
serve lists kept somewhere else, give `TodoService` another object with `TodoHa`'s three calls
and register it in `_wired` of src/haso_mcp/app/household.py.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict

from haso_house.domain import (
    MAX_TODO_ITEMS,
    CallContext,
    ConfirmationRound,
    EntityRef,
    EntryPoint,
    JsonValue,
    ReasonCode,
    TodoItem,
    TodoItemRequest,
    ToolEnvelope,
    ToolOutcome,
)
from haso_house.ha import TodoHa
from haso_house.household.asking import FIRST_ROUND, Write, todo_question
from haso_house.household.config import TodoConfig
from haso_house.household.service import HouseholdDesk
from haso_house.ports import HouseError, HouseNotSyncedError, LogEvent

_UNKNOWN_LIST = "I don't know a list called that."
_NOT_ON_THE_LIST = "I can't find that on the list."
_SEVERAL_MATCH = "More than one item matches that, so I've left them."

type _Work[AnswerT] = Callable[[EntityRef], Awaitable[AnswerT]]


class TodoService:
    """Implements `TodoUseCase`. Every call runs inside `HouseholdDesk.serve`."""

    def __init__(self, desk: HouseholdDesk, ha: TodoHa, config: TodoConfig) -> None:
        self._desk = desk
        self._ha = ha
        self._config = config

    async def todo_list(self, ctx: CallContext, list_name: str | None) -> ToolEnvelope:
        """Answer the open items' summaries, at most `MAX_TODO_ITEMS`, as untrusted text."""
        name = self._named(list_name)

        async def read(todo_list: EntityRef) -> ToolEnvelope:
            items = await self._ha.open_items(todo_list)
            shown, cut = items[:MAX_TODO_ITEMS], len(items) > MAX_TODO_ITEMS
            self._desk.telemetry.event(
                LogEvent.HOUSEHOLD_TODO_READ, items=len(shown), truncated=cut
            )
            summaries: list[JsonValue] = [item.summary for item in shown]
            detail: dict[str, JsonValue] = {"untrusted": True, "list": name, "items": summaries}
            # Said only when the list was cut: what is read out is then not all there is.
            return ToolEnvelope.ok(detail=detail | ({"truncated": True} if cut else {}))

        return await self._desk.serve(ctx, EntryPoint.TODO_LIST, self._on(name, read), text=name)

    async def todo_add(
        self,
        ctx: CallContext,
        request: TodoItemRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolOutcome:
        """Add one item, in an untainted session only."""

        async def add(todo_list: EntityRef) -> ToolEnvelope:
            await self._ha.add(todo_list, request.item)
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_TODO_ADDED)
            return ToolEnvelope.ok(say="Added.")

        return await self._write(ctx, EntryPoint.TODO_ADD, request, add, confirmation)

    async def todo_done(
        self,
        ctx: CallContext,
        request: TodoItemRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolOutcome:
        """Complete the ONE open item that matches; none and several change nothing.

        The list is read to find it, and nothing of what was read is answered: no taint.
        """

        async def complete(todo_list: EntityRef) -> ToolEnvelope:
            item = await self._the_one(todo_list, request)
            if isinstance(item, ToolEnvelope):
                return item
            await self._ha.complete(todo_list, item)
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_TODO_COMPLETED)
            return ToolEnvelope.ok(say="Ticked off.")

        return await self._write(ctx, EntryPoint.TODO_DONE, request, complete, confirmation)

    async def _the_one(
        self, todo_list: EntityRef, request: TodoItemRequest
    ) -> TodoItem | ToolEnvelope:
        """The ONE open item that matches, or the answer that none or several do."""
        wanted = _folded(request.item)
        matches = [item for item in await self._ha.open_items(todo_list) if _folded(item) == wanted]
        if len(matches) == 1:
            return matches[0]
        say = _SEVERAL_MATCH if matches else _NOT_ON_THE_LIST
        return ToolEnvelope.because(ReasonCode.NO_MATCH, say=say, detail={"matches": len(matches)})

    async def _write(
        self,
        ctx: CallContext,
        tool: EntryPoint,
        request: TodoItemRequest,
        work: _Work[ToolEnvelope],
        confirmation: ConfirmationRound,
    ) -> ToolOutcome:
        name, done = self._named(request.list_name), tool is EntryPoint.TODO_DONE

        async def question(todo_list: EntityRef) -> str | ToolEnvelope:
            found = await self._the_one(todo_list, request) if done else None
            if isinstance(found, ToolEnvelope):
                return found
            return todo_question(done, request.item, name)

        # The audit record holds the list's name and the item as a dictated note's text is held.
        text = f"{name}: {request.item}"
        write = Write(tool, asdict(request), self._on(name, question))
        return await self._desk.write(ctx, write, self._on(name, work), confirmation, text=text)

    def _named(self, asked: str | None) -> str:
        """The owner's name for the list a call is about: names ignore case and outer spaces."""
        return self._config.default_name if asked is None else asked.strip().casefold()

    def _on[AnswerT](
        self, name: str, work: _Work[AnswerT]
    ) -> Callable[[], Awaitable[AnswerT | ToolEnvelope]]:
        """`work` on the list the owner gave this name, with every expected failure an envelope."""

        async def guarded() -> AnswerT | ToolEnvelope:
            todo_list = self._config.ref_of(name)
            if todo_list is None:
                names: list[JsonValue] = list(self._config.names)
                return ToolEnvelope.because(
                    ReasonCode.NO_MATCH, say=_UNKNOWN_LIST, detail={"lists": names}
                )
            try:
                return await work(todo_list)
            except HouseNotSyncedError:
                return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
            except HouseError:  # down, late, refused, unreadable, or the reference names no list
                return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)

        return guarded


def _folded(item: TodoItem | str) -> str:
    """How two summaries are compared: case and white space at either end do not count."""
    return (item if isinstance(item, str) else item.summary).strip().casefold()

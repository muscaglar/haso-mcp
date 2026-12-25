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

from haso_house.domain import (
    MAX_TODO_ITEMS,
    CallContext,
    EntityRef,
    EntryPoint,
    JsonValue,
    ReasonCode,
    TodoItem,
    TodoItemRequest,
    ToolEnvelope,
)
from haso_house.ha import TodoHa
from haso_house.household.config import TodoConfig
from haso_house.household.notes import folded
from haso_house.household.service import HouseholdDesk
from haso_house.ports import HouseError, HouseNotSyncedError, LogEvent

_UNKNOWN_LIST = "I don't know a list called that."
_NOT_ON_THE_LIST = "I can't find that on the list."
_SEVERAL_MATCH = "More than one item matches that, so I've left them."

type _Work = Callable[[EntityRef], Awaitable[ToolEnvelope]]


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

    async def todo_add(self, ctx: CallContext, request: TodoItemRequest) -> ToolEnvelope:
        """Add every item of the call, in an untainted session only.

        One after the other, so that they stand on the list as they were said. The first that
        fails ends the call: what was added is said, and what was not is named in `detail`, in
        the caller's own words. One that failed may still land, if its answer was only late.
        """

        async def add(todo_list: EntityRef) -> ToolEnvelope:
            for done, item in enumerate(request.items):
                try:
                    await self._ha.add(todo_list, item)
                except HouseError:
                    if done == 0:
                        raise
                    return _added_some(request.items, done)
                self._desk.telemetry.event(LogEvent.HOUSEHOLD_TODO_ADDED)
            total = len(request.items)
            return ToolEnvelope.ok(say="Added." if total == 1 else f"Added {total} things.")

        return await self._write(ctx, EntryPoint.TODO_ADD, request, add)

    async def todo_done(self, ctx: CallContext, request: TodoItemRequest) -> ToolEnvelope:
        """Complete the ONE open item that matches; none and several change nothing.

        The list is read to find it, and nothing of what was read is answered: no taint.
        """

        async def complete(todo_list: EntityRef) -> ToolEnvelope:
            wanted = _folded(request.item)
            matches = [
                item for item in await self._ha.open_items(todo_list) if _folded(item) == wanted
            ]
            if len(matches) != 1:
                say = _SEVERAL_MATCH if matches else _NOT_ON_THE_LIST
                return ToolEnvelope.because(
                    ReasonCode.NO_MATCH, say=say, detail={"matches": len(matches)}
                )
            await self._ha.complete(todo_list, matches[0])
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_TODO_COMPLETED)
            return ToolEnvelope.ok(say="Ticked off.")

        return await self._write(ctx, EntryPoint.TODO_DONE, request, complete)

    async def _write(
        self, ctx: CallContext, tool: EntryPoint, request: TodoItemRequest, work: _Work
    ) -> ToolEnvelope:
        name = self._named(request.list_name)
        # The audit record holds the list's name and the item as a dictated note's text is held.
        text = f"{name}: {'; '.join(request.items)}"
        return await self._desk.serve(ctx, tool, self._on(name, work), writes=True, text=text)

    def _named(self, asked: str | None) -> str:
        """The owner's name for the list a call is about: names ignore case and outer spaces.

        A person says "the shopping list" of a list called "shopping", or "shopping list", and so
        may a model. The owner's own words come first; else ONE name must come down to the same.
        """
        if asked is None:
            return self._config.default_name
        name = asked.strip().casefold()
        bare = name.removeprefix("the ").strip()
        for exact in (name, bare):
            if exact in self._config.names:
                return exact
        meant = [each for each in self._config.names if _core(each) == _core(bare)]
        return meant[0] if len(meant) == 1 else name

    def _on(self, name: str, work: _Work) -> Callable[[], Awaitable[ToolEnvelope]]:
        """`work` on the list the owner gave this name, with every expected failure an envelope."""

        async def guarded() -> ToolEnvelope:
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


def _added_some(items: tuple[str, ...], done: int) -> ToolEnvelope:
    left: list[JsonValue] = list(items[done:])
    say = f"I added {done} of {len(items)} things, and couldn't add the rest."
    return ToolEnvelope.because(
        ReasonCode.SOME_CALLS_FAILED, say=say, detail={"added": done, "not_added": left}
    )


def _core(name: str) -> str:
    """A list's name without the words that only say that it is a list."""
    return name.removeprefix("the ").removesuffix(" list").strip()


def _folded(item: TodoItem | str) -> str:
    """How two summaries are compared: as `folded` reads them, white space at either end aside."""
    return folded(item if isinstance(item, str) else item.summary).strip()

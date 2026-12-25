"""The to-do tools of the household mount: `todo_list`, `todo_add` and `todo_done`.

The lists are Home Assistant's own to-do entities, and ONLY the ones household.yaml names: a
caller picks one by the owner's word for it and never sees or sends an entity. Reads and writes
go through `TodoHa`, the household's own narrow path; nothing here reaches the executor.

This source has no port of its own: its double is the in-memory house behind a `FakeHaLink`. To
serve lists kept somewhere else, give `TodoService` another object with `TodoHa`'s three calls
and register it in `_wired` of src/haso_mcp/app/household.py.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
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
from haso_house.household.notes import folded
from haso_house.household.service import HouseholdDesk
from haso_house.ports import (
    HouseError,
    HouseNotSyncedError,
    LogEvent,
    wait_at_most,
)

SEVERAL_WITHIN_S = 6.0
"""How long a call about several items goes on: less than a node waits for an answer (a common
limit is eight seconds). A node that gave up would hear neither what is done nor what is left."""

_UNKNOWN_LIST = "I don't know a list called that."
_NOT_ON_THE_LIST = "I can't find that on the list."
_SEVERAL_MATCH = "More than one item matches that, so I've left them."
_MOST_SAID_BACK = 200
"""Characters: of more items than this holds, the answer says only how many they are."""

type _Work[AnswerT] = Callable[[EntityRef], Awaitable[AnswerT]]
type _Found = Mapping[str, Sequence[TodoItem]]
"""The open items that match each item of a call of `todo_done`."""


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
        """Add every item of the call, each once, in an untainted session only.

        One after the other, so that they stand on the list as they were said. The first that
        fails ends the call, and so does its time: the answer names what was not added, in the
        caller's own words, apart from the one whose answer was only late, which may have been.
        """
        started = self._desk.clock.monotonic()

        async def add(todo_list: EntityRef) -> ToolEnvelope:
            async def one(item: str) -> None:
                await self._ha.add(todo_list, item)
                self._desk.telemetry.event(LogEvent.HOUSEHOLD_TODO_ADDED)

            items = tuple(_meant_once(request.items).values())
            done, unsure = await self._one_by_one(items, one, started)
            if done == len(items):
                return ToolEnvelope.ok(say="Added." if done == 1 else f"Added {done} things.")
            lost = {
                "unknown": ("I'm not sure that {} was added.", items[done : done + unsure]),
                "not_added": ("I couldn't add {}.", items[done + unsure :]),
            }
            return _some_of_it("added", done, len(items), lost)

        return await self._write(ctx, EntryPoint.TODO_ADD, request, add, confirmation)

    async def todo_done(
        self,
        ctx: CallContext,
        request: TodoItemRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolOutcome:
        """Complete, for each item of the call, the ONE open item that matches.

        One that none or several match changes nothing, and the answer says which. The list is
        read once to find them, and nothing of what was read is answered: no taint.
        """
        started = self._desk.clock.monotonic()

        async def complete(todo_list: EntityRef) -> ToolEnvelope:
            found = await self._found(todo_list, request)
            if isinstance(found, ToolEnvelope):
                return found

            async def one(item: str) -> None:
                await self._ha.complete(todo_list, found[item][0])
                self._desk.telemetry.event(LogEvent.HOUSEHOLD_TODO_COMPLETED)

            done, unsure = await self._one_by_one(_sure(found), one, started)
            if done == len(found):
                return ToolEnvelope.ok(
                    say="Ticked off." if done == 1 else f"Ticked off {done} things."
                )
            return _ticked_off_in_part(found, done, unsure)

        return await self._write(ctx, EntryPoint.TODO_DONE, request, complete, confirmation)

    async def _found(self, todo_list: EntityRef, request: TodoItemRequest) -> _Found | ToolEnvelope:
        """The open items that match each item of the call.

        The answer, when the call is about one thing and not ONE open item matches it.
        """
        still_open = await self._ha.open_items(todo_list)
        found = {
            item: [each for each in still_open if _folded(each) == wanted]
            for wanted, item in _meant_once(request.items).items()
        }
        if len(found) == 1 and len(matches := next(iter(found.values()))) != 1:
            say = _SEVERAL_MATCH if matches else _NOT_ON_THE_LIST
            return ToolEnvelope.because(
                ReasonCode.NO_MATCH, say=say, detail={"matches": len(matches)}
            )
        return found

    async def _one_by_one(
        self, items: Sequence[str], do: Callable[[str], Awaitable[None]], started: float
    ) -> tuple[int, bool]:
        """`do` each item until one fails or time is up: how many are done, and is the next unsure.

        Unsure is one that was sent and never answered: it may have been done. The first has the
        facade's own time, as the only one of a call has, and rises when it failed for certain.
        The others share what is left of `SEVERAL_WITHIN_S`: none is begun that would not end in
        it at the pace of the slowest so far.
        """
        clock, slowest = self._desk.clock, 0.0
        for done, item in enumerate(items):
            began = clock.monotonic()
            left = SEVERAL_WITHIN_S - (began - started)
            if done and slowest >= left:
                return done, False
            try:
                await (wait_at_most(clock, do(item), left) if done else do(item))
            except (HouseError, TimeoutError) as error:
                unsure = not isinstance(error, HouseError) or error.maybe_done
                if not (done or unsure):
                    raise
                return done, unsure
            slowest = max(slowest, clock.monotonic() - began)
        return len(items), False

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
            if not done:
                self._ha.check(todo_list)
                return todo_question(done, tuple(_meant_once(request.items).values()), name)
            found = await self._found(todo_list, request)
            if isinstance(found, ToolEnvelope):
                return found
            if not _sure(found):  # a yes would do nothing: said now, and nobody is asked
                return _ticked_off_in_part(found, 0, False)
            # Those the list does not have as well: one may stand on it by the time of the yes.
            return todo_question(done, tuple(found), name)

        # The audit record holds the list's name and the item as a dictated note's text is held.
        text = f"{name}: {'; '.join(request.items)}"
        write = Write(tool, asdict(request), self._on(name, question))
        return await self._desk.write(ctx, write, self._on(name, work), confirmation, text=text)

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


def _sure(found: _Found) -> list[str]:
    """The items of the call that ONE open item matches: those that can be ticked off."""
    return [item for item, matches in found.items() if len(matches) == 1]


def _ticked_off_in_part(found: _Found, done: int, unsure: bool) -> ToolEnvelope:
    """The answer when the first `done` of the sure ones went, and maybe the next, and no more."""
    sure = _sure(found)
    lost = {
        "unknown": ("I'm not sure that {} was ticked off.", sure[done : done + unsure]),
        "not_ticked_off": ("I couldn't tick off {}.", sure[done + unsure :]),
        "not_found": (
            "I can't find {} on the list.",
            [item for item, matches in found.items() if not matches],
        ),
        "several_match": (
            "More than one item matches {}.",
            [item for item, matches in found.items() if len(matches) > 1],
        ),
    }
    return _some_of_it("ticked off", done, len(found), lost)


def _some_of_it(
    past: str, done: int, total: int, lost: Mapping[str, tuple[str, Sequence[str]]]
) -> ToolEnvelope:
    """The answer to a call about several items of which not all were done: which, and why.

    `lost` holds, under its key in `detail`, what is said of the items with that fate. They are
    the caller's own words, said back because a person who only hears a number cannot act on it.
    """
    detail: dict[str, JsonValue] = {past.replace(" ", "_"): done}
    said = [f"I {past} {done} of {total} things."] if done else []
    for key, (sentence, items) in lost.items():
        if items:
            detail[key] = list(items)
            said.append(sentence.format(_aloud(items)))
    # Nothing done, and nothing failed: not one of them is on the list, or it could be several.
    maybe = done or "unknown" in detail
    reason = ReasonCode.SOME_CALLS_FAILED if maybe else ReasonCode.NO_MATCH
    return ToolEnvelope.because(reason, say=" ".join(said), detail=detail)


def _aloud(items: Sequence[str]) -> str:
    """Say "tea", "tea and milk" or "tea, milk and eggs"; only how many, when that is too long."""
    *first, last = items
    named = f"{', '.join(first)} and {last}" if first else last
    return named if len(named) <= _MOST_SAID_BACK else f"{len(items)} of them"


def _core(name: str) -> str:
    """A list's name without the words that only say that it is a list."""
    return name.removeprefix("the ").removesuffix(" list").strip()


def _meant_once(items: Sequence[str]) -> dict[str, str]:
    """The items of a call by how they are compared, the first of each: twice is meant once."""
    first: dict[str, str] = {}
    for item in items:
        first.setdefault(_folded(item), item)
    return first


def _folded(item: TodoItem | str) -> str:
    """How two summaries are compared: as `folded` reads them, white space at either end aside."""
    return folded(item if isinstance(item, str) else item.summary).strip()

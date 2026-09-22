"""`TodoHa`: the to-do lists household.yaml names, and nothing a caller could aim.

Three services that are sent as service calls are where a wider door would open: so the facade
takes WHICH configured list, the item text and (to complete) an item it read itself, finds the
entity by reference on the mirror, and builds three request types that can only name a to-do list.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from haso_house.domain import (
    AddTodoItem,
    CallService,
    CompleteTodoItem,
    EntityId,
    EntityRef,
    GetTodoItems,
    InvalidValueError,
    TodoItem,
)
from haso_house.ha import TodoHa
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseUnavailableError,
)
from haso_house.testing import make_entity
from tests.ha_facades.voice_rig import VoiceRig, voice_rig

SHOPPING = EntityRef("todo", "shopping_list", "elm-shopping")
LIST_ID = EntityId("todo.shopping")


def _rig() -> tuple[VoiceRig, TodoHa]:
    rig = voice_rig()
    rig.house.add_entity(make_entity(LIST_ID, platform=SHOPPING.platform, unique_id="elm-shopping"))
    rig.house.todo_lists[LIST_ID] = [{"summary": "Bread", "uid": "b", "status": "needs_action"}]
    rig.resync()
    return rig, TodoHa(rig.link, rig.view, [SHOPPING])


def test_the_facade_offers_three_calls_and_none_takes_a_domain_a_service_or_an_entity_id() -> None:
    public = {name for name, _ in inspect.getmembers(TodoHa) if not name.startswith("_")}
    taken = {name: list(inspect.signature(getattr(TodoHa, name)).parameters) for name in public}

    assert taken == {
        "open_items": ["self", "todo_list"],
        "add": ["self", "todo_list", "summary"],
        "complete": ["self", "todo_list", "item"],
    }


async def test_it_reads_adds_and_completes_on_the_configured_list_and_changes_no_state() -> None:
    rig, todo = _rig()
    before = rig.house.states()

    await todo.add(SHOPPING, "Oat milk")
    bread, milk = await todo.open_items(SHOPPING)
    await todo.complete(SHOPPING, bread)

    assert rig.link.asked == [
        AddTodoItem(LIST_ID, "Oat milk"),
        GetTodoItems(LIST_ID),
        CompleteTodoItem(LIST_ID, "b"),
    ]
    assert rig.link.timeouts == [10.0, 6.0, 10.0]
    assert await todo.open_items(SHOPPING) == (milk,)
    assert not [request for request in rig.link.asked if isinstance(request, CallService)]
    assert rig.link.service_calls == () and rig.house.states() == before


async def test_an_item_without_a_uid_is_completed_by_the_summary_that_was_read() -> None:
    rig, todo = _rig()

    await todo.complete(SHOPPING, TodoItem("Bread"))

    assert rig.link.asked == [CompleteTodoItem(LIST_ID, "Bread")]


async def test_the_list_is_found_by_its_reference_whatever_it_is_called_today() -> None:
    rig, todo = _rig()
    rig.house.rename(LIST_ID, EntityId("todo.groceries"))
    rig.house.todo_lists[EntityId("todo.groceries")] = rig.house.todo_lists.pop(LIST_ID)
    rig.resync()

    await todo.open_items(SHOPPING)

    assert rig.link.asked == [GetTodoItems(EntityId("todo.groceries"))]


@pytest.mark.parametrize(
    ("configured", "asked", "error"),
    [
        pytest.param(
            [SHOPPING], EntityRef("todo", "local_todo", "x"), InvalidValueError, id="unlisted"
        ),
        pytest.param(
            [EntityRef("todo", "local_todo", "gone")],
            EntityRef("todo", "local_todo", "gone"),
            HouseUnavailableError,
            id="resolves to nothing",
        ),
        pytest.param(
            [EntityRef("todo", "hue", "elm-hallway-ceiling")],
            EntityRef("todo", "hue", "elm-hallway-ceiling"),  # the unique id of a LIGHT
            HouseUnavailableError,
            id="another domain's unique id",
        ),
    ],
)
async def test_a_list_that_is_not_configured_or_is_no_to_do_list_of_the_house_asks_nothing(
    configured: list[EntityRef], asked: EntityRef, error: type[Exception]
) -> None:
    rig, _ = _rig()
    todo = TodoHa(rig.link, rig.view, configured)

    for call in (todo.open_items(asked), todo.add(asked, "x"), todo.complete(asked, TodoItem("x"))):
        with pytest.raises(error):
            await call

    assert rig.link.asked == []


async def test_an_unsynced_mirror_and_a_refusing_house_reach_the_caller_as_house_errors() -> None:
    rig, todo = _rig()
    rig.link.fail_next(AddTodoItem, HaRequestFailedError("service_not_found"))

    with pytest.raises(HaRequestFailedError):
        await todo.add(SHOPPING, "Oat milk")

    rig.view.replace(None)  # the link went down: the mirror serves no snapshot
    with pytest.raises(HouseNotSyncedError):
        await todo.open_items(SHOPPING)


async def test_a_read_that_never_comes_is_given_up_on_after_six_virtual_seconds() -> None:
    rig, todo = _rig()
    rig.link.hold(GetTodoItems)
    read = asyncio.ensure_future(todo.open_items(SHOPPING))

    await rig.clock.advance(5.9)
    assert not read.done()
    await rig.clock.advance(0.1)

    with pytest.raises(HaRequestTimeoutError):
        await read

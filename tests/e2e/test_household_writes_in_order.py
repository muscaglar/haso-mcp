"""What is asked before a household write, what is told after it, and what `undo` then means.

Behind the real server, with the house as it may be at that moment: away, without the list, or
answering too late. The questions of a house in order: tests/e2e/test_household_questions.py.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import (
    AddTodoItem,
    AuditKind,
    CallService,
    ClientConfirm,
    EntityId,
    NotifyPhone,
    StartSpeechScript,
)
from haso_house.ports import HaRequestFailedError
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    kitchen_node,
    make_entity,
)
from tests.e2e.harness import Answer, Cottage, act, edited_clients, open_cottage, turn

HOUSEHOLD = "/household/mcp"
SPEAKER, SHOPPING = EntityId("script.speak_in_room"), EntityId("todo.shopping")
PHONE = "mobile_app_ben_phone"
YAML = """\
notes: {{directory: {notes}}}
todo:
  lists:
    - {{name: shopping, entity: {{domain: todo, platform: shopping_list, unique_id: elm-shopping}}}}
phones: {{people: [{{name: Ben, notify: {phone}}}]}}
speech:
  script: {{domain: script, platform: script, unique_id: elm-speak-in-room}}
  rooms: [{{name: Snug}}]
"""
WRITES: dict[str, dict[str, Any]] = {
    "notes_append": {"text": "feed the cat"},
    "todo_add": {"item": "oat milk"},
    "todo_done": {"item": "bread"},
    "send_to_phone": {"person": "Ben", "text": "back by six"},
    "say_in_room": {"room": "Snug", "text": "Dinner is ready"},
}
AWAY = ("unavailable", "house_unavailable")
MAYBE = ("partial", "some_calls_failed")
ASKED = ("needs_confirmation", "soft_confirmation_required")


def _furnish(house: FakeHouse) -> None:
    house.phones = {PHONE: []}
    house.add_entity(make_entity(SPEAKER, platform="script", unique_id="elm-speak-in-room"))
    house.add_entity(make_entity(SHOPPING, platform="shopping_list", unique_id="elm-shopping"))
    house.todo_lists[SHOPPING] = [{"summary": "Bread", "uid": "b", "status": "needs_action"}]


@pytest.fixture(params=[None])
async def cottage(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncGenerator[Cottage]:
    """Elm Cottage with a household, and a kitchen node whose own `confirm` is the parameter."""
    (tmp_path / "notes").mkdir()
    household = tmp_path / "household.yaml"
    household.write_text(YAML.format(notes=tmp_path / "notes", phone=PHONE))
    kitchen = client_entry(replace(kitchen_node(), confirm=request.param), KITCHEN_NODE_KEY)
    clients = edited_clients("kitchen-node", kitchen)
    async with open_cottage(_furnish, clients=clients, household_file=household) as opened:
        yield opened


ASKS_FIRST = pytest.mark.parametrize("cottage", [ClientConfirm.ALWAYS], indirect=True, ids=[""])


async def _write(cottage: Cottage, tool: str, arguments: dict[str, Any], **more: Any) -> Answer:
    return await cottage.call(
        KITCHEN_NODE_KEY, tool, arguments, claims=turn(), mount=HOUSEHOLD, **more
    )


def _list(cottage: Cottage) -> list[Any]:
    rows = cottage.house.todo_lists[SHOPPING]
    return [row["summary"] for row in rows if row["status"] != "completed"]


# ------------------------------------------------------------------------- before: who is asked


@ASKS_FIRST
@pytest.mark.parametrize("tool", ["todo_add", "todo_done", "send_to_phone", "say_in_room"])
async def test_nobody_is_asked_about_a_write_while_home_assistant_is_away(
    cottage: Cottage, tool: str
) -> None:
    # Asked, a person says yes and hears that the house isn't answering, and the yes is used up.
    cottage.link.disconnect()

    away = await _write(cottage, tool, WRITES[tool])

    assert (away.envelope["status"], away.state) == ("unavailable", None)
    assert cottage.records(AuditKind.CHALLENGE) == []

    cottage.link.reconnect()
    await cottage.clock.advance(1.0)  # the mirror has loaded the house again
    assert (await _write(cottage, tool, WRITES[tool])).outcome == ASKED


@ASKS_FIRST
@pytest.mark.parametrize(("tool", "gone"), [("todo_add", SHOPPING), ("say_in_room", SPEAKER)])
async def test_nobody_is_asked_about_a_list_or_a_script_the_house_no_longer_has(
    cottage: Cottage, tool: str, gone: EntityId
) -> None:
    cottage.house.remove(gone)
    await cottage.clock.advance(1.0)

    answered = await _write(cottage, tool, WRITES[tool])

    assert (answered.outcome, answered.state) == (AWAY, None)
    assert cottage.records(AuditKind.CHALLENGE) == []


@ASKS_FIRST
async def test_a_question_names_a_thing_said_twice_once_and_the_yes_adds_it_once(
    cottage: Cottage,
) -> None:
    eggs = {"item": "eggs", "also": ["eggs", "Eggs", "milk"]}

    asked = await _write(cottage, "todo_add", eggs)
    added = await _write(cottage, "todo_add", eggs, state=asked.state, confirm=True)

    assert asked.envelope["say"] == "Shall I add eggs and milk to the shopping list?"
    assert added.envelope["say"] == "Added 2 things."
    assert _list(cottage) == ["Bread", "eggs", "milk"]


@ASKS_FIRST
async def test_a_question_about_a_note_says_the_title_that_the_phone_shows_first(
    cottage: Cottage,
) -> None:
    note = WRITES["send_to_phone"] | {"title": "Ana is hurt"}

    asked = await _write(cottage, "send_to_phone", note)

    assert asked.envelope["say"] == (
        "Shall I send the note back by six, titled Ana is hurt, to Ben's phone?"
    )


# --------------------------------------------------------------- after: the answer that was lost


@ASKS_FIRST
@pytest.mark.parametrize(
    ("tool", "kind", "told"),
    [
        ("todo_add", AddTodoItem, "I'm not sure that oat milk was added."),
        ("send_to_phone", NotifyPhone, "I'm not sure that it was sent to Ben's phone."),
        ("say_in_room", StartSpeechScript, "I'm not sure that it was said in the Snug."),
    ],
)
async def test_a_yes_whose_write_may_have_been_done_is_told_so_and_again_when_it_is_sent_again(
    cottage: Cottage, tool: str, kind: Any, told: str
) -> None:
    asked = await _write(cottage, tool, WRITES[tool])
    cottage.link.answer_late(kind, 12.0)
    yes = cottage.begin(_write(cottage, tool, WRITES[tool], state=asked.state, confirm=True))

    late = await cottage.finish(yes, after_s=10.0)
    again = await _write(cottage, tool, WRITES[tool], state=asked.state, confirm=True)

    assert (late.outcome, late.envelope["say"]) == (MAYBE, told)
    assert again.outcome == ("refused", "challenge_unknown")
    assert again.envelope["say"] == told
    assert sum(isinstance(request, kind) for request in cottage.link.asked) == 1


# ------------------------------------------------------------------------- after: "undo that"


async def _light_on(cottage: Cottage) -> None:
    lit = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling]))
    assert lit.outcome == ("ok", None)


async def _undo(cottage: Cottage) -> Answer:
    return await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"})


@pytest.mark.parametrize("tool", WRITES)
async def test_undo_after_a_household_write_does_not_reverse_the_light_before_it(
    cottage: Cottage, tool: str
) -> None:
    await _light_on(cottage)
    assert (await _write(cottage, tool, WRITES[tool])).outcome == ("ok", None)
    before = len(cottage.link.asked)

    undone = await _undo(cottage)

    assert undone.outcome == ("refused", "not_undoable")
    assert not any(isinstance(each, CallService) for each in cottage.link.asked[before:])
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"


async def test_undo_after_an_item_that_may_have_been_added_reverses_nothing_either(
    cottage: Cottage,
) -> None:
    await _light_on(cottage)
    cottage.link.answer_late(AddTodoItem, 12.0)
    adding = cottage.begin(_write(cottage, "todo_add", WRITES["todo_add"]))
    assert (await cottage.finish(adding, after_s=10.0)).outcome == MAYBE

    assert (await _undo(cottage)).outcome == ("refused", "not_undoable")


def _refuses(cottage: Cottage) -> dict[str, Any]:
    cottage.link.fail_next(AddTodoItem, HaRequestFailedError("service_not_found"))
    return WRITES["todo_add"]


def _knows_no_such_list(cottage: Cottage) -> dict[str, Any]:
    return WRITES["todo_add"] | {"list": "garden"}


@pytest.mark.parametrize("fails", [_refuses, _knows_no_such_list], ids=["refused", "no such list"])
async def test_a_write_that_did_nothing_leaves_the_light_to_be_undone(
    cottage: Cottage, fails: Callable[[Cottage], dict[str, Any]]
) -> None:
    await _light_on(cottage)
    arguments = fails(cottage)
    assert (await _write(cottage, "todo_add", arguments)).envelope["status"] != "ok"

    undone = await _undo(cottage)

    assert (undone.outcome, undone.detail["changed"]) == (("ok", None), [Elm.kitchen_ceiling])


async def test_a_question_that_was_only_asked_leaves_the_light_to_be_undone(
    cottage: Cottage,
) -> None:
    await _light_on(cottage)
    asking = replace(kitchen_node(), confirm=ClientConfirm.ALWAYS)
    asks_first = client_entry(asking, KITCHEN_NODE_KEY)
    await cottage.edit_clients(edited_clients("kitchen-node", asks_first, serial=5))
    asked = await _write(cottage, "todo_add", WRITES["todo_add"])
    assert asked.outcome == ASKED
    no = await _write(cottage, "todo_add", WRITES["todo_add"], state=asked.state, confirm=False)
    assert no.outcome == ("refused", "confirmation_declined")

    assert (await _undo(cottage)).outcome == ASKED, "there is something to undo"

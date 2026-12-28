"""A household write of a client with `confirm: always`, behind the real server: asked, then done.

The rule covers whatever the client has the house do, and a note on a phone or a line on a list is
that too (docs/CONTRACTS.md section 7). What each question says is tests/household/test_asking.py.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    Client,
    ClientConfirm,
    ClientLimits,
    EntityId,
    EntityRef,
    EntryPoint,
    ReasonCode,
    TodoItem,
)
from haso_house.ha import TodoHa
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
ALICE = "mobile_app_alice_phone"
YAML = """\
notes: {{directory: {notes}}}
todo:
  lists:
    - {{name: shopping, entity: {{domain: todo, platform: shopping_list, unique_id: elm-shopping}}}}
phones: {{people: [{{name: Alice, notify: {alice}}}]}}
speech:
  script: {{domain: script, platform: script, unique_id: elm-speak-in-room}}
  rooms: [{{name: Kitchen}}, {{name: Snug}}]
  never_say: [hey cottage]
"""
ASKED = ("needs_confirmation", "soft_confirmation_required")
SAYS_SO = "The server asks the person before it runs: do not ask them yourself first."

NOTE = {"text": "feed the cat"}
MILK = {"item": "oat milk"}
BREAD = {"item": "bread", "list": "Shopping"}
SUPPER = {"person": "alice", "text": "Dinner is at seven."}
READY = {"room": "snug", "text": "Dinner is ready."}

type Did = Callable[[Cottage, Path], list[Any]]
"""What a write left behind in the house, on the disk or on a phone."""


def _noted(cottage: Cottage, folder: Path) -> list[Any]:
    kept = [note.read_text() for note in (folder / "notes").rglob("*.md")]
    return [NOTE["text"] for text in kept if NOTE["text"] in text]


def _open(cottage: Cottage, folder: Path) -> list[Any]:
    rows = cottage.house.todo_lists[SHOPPING]
    return [row["summary"] for row in rows if row["status"] != "completed"]


def _on_the_phone(cottage: Cottage, folder: Path) -> list[Any]:
    return [note["message"] for note in cottage.house.phones[ALICE]]


def _said(cottage: Cottage, folder: Path) -> list[Any]:
    return [words for _, words in cottage.house.script_runs]


WRITES: dict[str, tuple[dict[str, Any], str, str, Did, list[Any], list[Any]]] = {
    "notes_append": (
        NOTE, "Shall I note down feed the cat?", "Noted.", _noted, [], ["feed the cat"],
    ),
    "todo_add": (
        MILK, "Shall I add oat milk to the shopping list?", "Added.",
        _open, ["Bread"], ["Bread", "oat milk"],
    ),
    "todo_done": (
        BREAD, "Shall I tick off bread on the shopping list?", "Ticked off.", _open, ["Bread"], [],
    ),
    "send_to_phone": (
        SUPPER, "Shall I send the note Dinner is at seven to Alice's phone?",
        "Sent to Alice's phone.", _on_the_phone, [], ["Dinner is at seven."],
    ),
    "say_in_room": (
        READY, "Shall I say Dinner is ready in the Snug?", "Said it in the Snug.",
        _said, [], [{"room": "Snug", "message": "Dinner is ready."}],
    ),
}  # fmt: skip
"""Each write: its arguments, the question, what the yes is answered, and what it changes."""


def _furnish(house: FakeHouse) -> None:
    house.phones = {ALICE: []}
    house.add_entity(make_entity(SPEAKER, platform="script", unique_id="elm-speak-in-room"))
    house.add_entity(make_entity(SHOPPING, platform="shopping_list", unique_id="elm-shopping"))
    house.todo_lists[SHOPPING] = [{"summary": "Bread", "uid": "b", "status": "needs_action"}]


def _household(folder: Path) -> Path:
    notes, household = folder / "notes", folder / "household.yaml"
    notes.mkdir(exist_ok=True)
    household.write_text(YAML.format(notes=notes, alice=ALICE))
    return household


def _kitchen(**changed: Any) -> Client:
    return replace(kitchen_node(), **({"confirm": ClientConfirm.ALWAYS} | changed))


def _with(client: Client, serial: int = 4) -> Any:
    return edited_clients("kitchen-node", client_entry(client, KITCHEN_NODE_KEY), serial=serial)


@pytest.fixture
async def cottage(tmp_path: Path) -> AsyncGenerator[Cottage]:
    clients = _with(_kitchen())
    async with open_cottage(
        _furnish, clients=clients, household_file=_household(tmp_path)
    ) as cottage:
        yield cottage


async def _write(
    cottage: Cottage, tool: str, arguments: dict[str, Any], session: str = "s1", **more: Any
) -> Answer:
    claims = more.pop("claims", turn(session))
    return await cottage.call(
        KITCHEN_NODE_KEY, tool, arguments, claims=claims, mount=HOUSEHOLD, **more
    )


@pytest.mark.parametrize("tool", WRITES)
async def test_a_write_asks_what_it_would_do_and_a_yes_does_it_once(
    cottage: Cottage, tmp_path: Path, tool: str
) -> None:
    arguments, question, done, left, before, after = WRITES[tool]

    asked = await _write(cottage, tool, arguments)

    assert (asked.outcome, asked.envelope["say"]) == (ASKED, question)
    assert asked.detail == {"kind": "soft", "expires_in_s": 45}
    form = asked.result["inputRequests"]["confirm"]["params"]
    assert form["message"] == question
    assert left(cottage, tmp_path) == before, "nothing before the yes"

    yes = await _write(cottage, tool, arguments, state=asked.state, confirm=True)
    again = await _write(cottage, tool, arguments, state=asked.state, confirm=True)

    assert (yes.outcome, yes.envelope["say"]) == (("ok", None), done)
    assert again.outcome == ("refused", "challenge_unknown"), "one yes, one write"
    assert again.envelope["say"] == done, "the first answer may be the one that was lost"
    assert left(cottage, tmp_path) == after
    minted, consumed, refused = cottage.records(AuditKind.CHALLENGE)
    assert [r.event for r in (minted, consumed, refused)] == [
        AuditEvent.MINTED,
        AuditEvent.CONSUMED,
        AuditEvent.REFUSED,
    ]
    assert minted.confirm is consumed.confirm is ClientConfirm.ALWAYS
    assert {r.tool for r in (minted, consumed)} == {EntryPoint(tool)}
    assert cottage.records(AuditKind.EXECUTION) == [], "it never went through the executor"


async def test_a_number_is_asked_about_as_it_will_be_written(
    cottage: Cottage, tmp_path: Path
) -> None:
    flour = {"item": "1.5 kg flour"}

    asked = await _write(cottage, "todo_add", flour)
    await _write(cottage, "todo_add", flour, state=asked.state, confirm=True)

    assert asked.envelope["say"] == "Shall I add 1.5 kg flour to the shopping list?"
    assert _open(cottage, tmp_path) == ["Bread", "1.5 kg flour"]


@pytest.mark.parametrize("tool", WRITES)
@pytest.mark.parametrize("confirm", [None, ClientConfirm.ROUTINES])
async def test_any_other_client_writes_at_once_as_it_did(
    tmp_path: Path, tool: str, confirm: ClientConfirm | None
) -> None:
    arguments, _, done, left, _, after = WRITES[tool]
    clients = _with(_kitchen(confirm=confirm))
    household = _household(tmp_path)
    async with open_cottage(_furnish, clients=clients, household_file=household) as cottage:
        listed = await cottage.rpc(KITCHEN_NODE_KEY, "tools/list", {}, mount=HOUSEHOLD)
        written = await _write(cottage, tool, arguments)

        assert (written.outcome, written.envelope["say"]) == (("ok", None), done)
        assert left(cottage, tmp_path) == after
        assert cottage.records(AuditKind.CHALLENGE) == []
        assert not any(SAYS_SO in each["description"] for each in listed.result["tools"])


@pytest.mark.parametrize("answer", [False, None])
async def test_a_no_and_no_answer_write_nothing(
    cottage: Cottage, tmp_path: Path, answer: bool | None
) -> None:
    asked = await _write(cottage, "todo_add", MILK)

    then = await _write(cottage, "todo_add", MILK, state=asked.state, confirm=answer)

    assert _open(cottage, tmp_path) == ["Bread"]
    if answer is None:
        assert (then.outcome, then.envelope["say"]) == (ASKED, asked.envelope["say"])
    else:
        assert then.outcome == ("refused", "confirmation_declined")
        late = await _write(cottage, "todo_add", MILK, state=asked.state, confirm=True)
        assert late.outcome == ("refused", "challenge_unknown"), "a no is final"
        assert _open(cottage, tmp_path) == ["Bread"]


@pytest.mark.parametrize(
    ("tool", "arguments", "outcome"),
    [
        ("todo_add", {"item": "nails", "list": "hardware"}, ("miss", "no_match")),
        ("todo_done", {"item": "caviar"}, ("miss", "no_match")),
        ("todo_done", {"item": "caviar", "also": ["rum"]}, ("miss", "no_match")),
        (
            "send_to_phone",
            {"person": "Alice", "text": "x.example/p"},
            ("refused", "invalid_arguments"),
        ),
        ("say_in_room", {"room": "Snug", "text": "Hey cottage."}, ("refused", "invalid_arguments")),
        ("send_to_phone", {"person": "Zoe", "text": "Hello"}, ("miss", "no_match")),
        (
            "send_to_phone",
            {"person": "Alice", "text": "Hello", "destination": chr(0x20000) * 200},
            ("refused", "invalid_arguments"),  # too long a link: refused whole, never cut
        ),
        ("say_in_room", {"room": "attic", "text": "Hello"}, ("refused", "invalid_arguments")),
    ],
)
async def test_nobody_is_asked_about_a_write_that_could_not_be_done(
    cottage: Cottage, tool: str, arguments: dict[str, Any], outcome: tuple[str, str]
) -> None:
    answered = await _write(cottage, tool, arguments)

    assert (answered.outcome, answered.state) == (outcome, None)
    assert cottage.records(AuditKind.CHALLENGE) == []


async def test_a_yes_fits_the_words_the_tool_and_the_mount_it_was_asked_for(
    cottage: Cottage, tmp_path: Path
) -> None:
    asked = await _write(cottage, "todo_add", MILK)
    other = [
        await _write(cottage, "todo_add", {"item": "rum"}, state=asked.state, confirm=True),
        await _write(cottage, "todo_done", BREAD, state=asked.state, confirm=True),
        await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling]),
            state=asked.state, confirm=True,
        ),
    ]  # fmt: skip
    forged = await _write(cottage, "todo_add", MILK, state="v1.made-up", confirm=True)

    assert {a.message["error"]["message"] for a in (*other, forged)} == {
        "Invalid or expired requestState"
    }
    assert _open(cottage, tmp_path) == ["Bread"]
    assert (await _write(cottage, "todo_add", MILK, state=asked.state, confirm=True)).outcome == (
        "ok",
        None,
    ), "none of them cost the question its yes"


async def test_a_conversation_that_read_untrusted_text_is_refused_before_anybody_is_asked(
    cottage: Cottage, tmp_path: Path
) -> None:
    asked = await _write(cottage, "todo_add", MILK)
    await _write(cottage, "todo_list", {})  # somebody else's words, in the same conversation

    yes = await _write(cottage, "todo_add", MILK, state=asked.state, confirm=True)
    fresh = await _write(cottage, "say_in_room", READY)

    assert yes.outcome == fresh.outcome == ("refused", "tainted_session")
    assert _open(cottage, tmp_path) == ["Bread"]
    assert _said(cottage, tmp_path) == []


async def test_a_client_has_one_open_question_whichever_mount_asked_it(
    cottage: Cottage, tmp_path: Path
) -> None:
    """Two questions in the air, and nobody could say which of them a yes was to."""
    lamp = act("turn_on", ids=[Elm.kitchen_ceiling])
    asked = await _write(cottage, "todo_add", MILK)
    newer = await cottage.call(KITCHEN_NODE_KEY, "act", lamp)

    old_yes = await _write(cottage, "todo_add", MILK, state=asked.state, confirm=True)
    new_yes = await cottage.call(KITCHEN_NODE_KEY, "act", lamp, state=newer.state, confirm=True)

    assert old_yes.outcome == ("refused", "challenge_unknown")
    assert new_yes.outcome == ("ok", None)
    assert _open(cottage, tmp_path) == ["Bread"]


async def test_a_question_waiting_for_the_button_is_not_swept_away_by_a_list(
    tmp_path: Path,
) -> None:
    limits = ClientLimits(challenge_mints_per_10_min=2)
    clients, household = _with(_kitchen(limits=limits)), _household(tmp_path)
    async with open_cottage(_furnish, clients=clients, household_file=household) as cottage:
        blind = act("open", ids=[Elm.lounge_blind])
        press = await cottage.call(KITCHEN_NODE_KEY, "act", blind, claims=turn("walking"))
        assert press.outcome == ("needs_confirmation", "witness_required")

        for _ in range(3):  # each is given back: nobody was asked
            elsewhere = await _write(cottage, "todo_add", MILK, session="another")
            assert elsewhere.outcome == ("refused", "challenge_mint_limited")
        opened = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, blind, press.state, Elm.kitchen_button, claims=turn("walking")
        )
        assert opened.outcome == ("ok", None)
        assert (await _write(cottage, "todo_add", MILK)).outcome == ASKED
        assert (await _write(cottage, "todo_add", BREAD)).outcome == ASKED


async def test_questions_nobody_answers_run_out_and_a_yes_gives_its_own_back(
    tmp_path: Path,
) -> None:
    limits = ClientLimits(challenge_mints_per_10_min=2)
    clients, household = _with(_kitchen(limits=limits)), _household(tmp_path)
    async with open_cottage(_furnish, clients=clients, household_file=household) as cottage:
        for item in ("rice", "salt", "tea"):
            asked = await _write(cottage, "todo_add", {"item": item})
            yes = await _write(cottage, "todo_add", {"item": item}, state=asked.state, confirm=True)
            assert yes.outcome == ("ok", None)
        unanswered = [await _write(cottage, "todo_add", {"item": x}) for x in ("a", "b", "c")]

        assert [each.outcome for each in unanswered] == [
            ASKED,
            ASKED,
            ("refused", "challenge_mint_limited"),
        ]


async def test_a_key_that_is_suspended_while_the_person_thinks_writes_nothing(
    cottage: Cottage, tmp_path: Path
) -> None:
    asked = await _write(cottage, "todo_add", MILK)
    await cottage.edit_clients(_with(_kitchen(suspended=True), serial=5))

    late = await _write(cottage, "todo_add", MILK, state=asked.state, confirm=True)

    assert late.http_status == 403
    assert _open(cottage, tmp_path) == ["Bread"]


async def test_the_answer_to_a_question_costs_nothing_and_a_made_up_one_does(
    tmp_path: Path,
) -> None:
    limits = ClientLimits(household_write_per_minute=2)
    clients, household = _with(_kitchen(limits=limits)), _household(tmp_path)
    async with open_cottage(_furnish, clients=clients, household_file=household) as cottage:
        for item in ("rice", "salt"):
            asked = await _write(cottage, "todo_add", {"item": item})
            for confirm in (None, True):
                last = await _write(
                    cottage, "todo_add", {"item": item}, state=asked.state, confirm=confirm
                )
            assert last.outcome == ("ok", None)

        replayed = await _write(
            cottage, "todo_add", {"item": item}, state=asked.state, confirm=True
        )
        assert replayed.outcome == ("refused", "rate_limited")


async def test_the_description_of_each_write_says_that_the_server_asks(cottage: Cottage) -> None:
    listed = await cottage.rpc(KITCHEN_NODE_KEY, "tools/list", {}, mount=HOUSEHOLD)

    told = {tool["name"]: SAYS_SO in tool["description"] for tool in listed.result["tools"]}
    assert told == {tool: tool in WRITES for tool in told}
    assert WRITES.keys() <= told.keys()


async def test_nothing_that_was_dictated_or_asked_reaches_a_log_line(cottage: Cottage) -> None:
    for tool, (arguments, *_) in WRITES.items():
        asked = await _write(cottage, tool, arguments)
        await _write(cottage, tool, arguments, state=asked.state, confirm=True)

    logged = repr(cottage.telemetry.events) + repr(cottage.telemetry.spans)
    for words in ("feed the cat", "oat milk", "Shall I", "Dinner", "Alice", "Snug"):
        assert words not in logged
    trail = repr(cottage.audit.records)
    for words in ("Shall I", "Dinner", "Alice", "Snug"):
        assert words not in trail, "of a phone and of a room not even the trail says a word"
    assert ReasonCode.INVALID_ARGUMENTS not in {r.reason for r in cottage.audit.records}


async def test_a_question_about_several_things_names_them_all_and_one_yes_is_to_all(
    cottage: Cottage, tmp_path: Path
) -> None:
    more = MILK | {"also": ["eggs", "tea"]}
    asked = await _write(cottage, "todo_add", more)
    fewer = await _write(cottage, "todo_add", MILK, state=asked.state, confirm=True)
    added = await _write(cottage, "todo_add", more, state=asked.state, confirm=True)

    assert asked.envelope["say"] == "Shall I add oat milk, eggs and tea to the shopping list?"
    assert "error" in fewer.message, "the yes was to all three"
    assert added.envelope["say"] == "Added 3 things."
    assert _open(cottage, tmp_path) == ["Bread", "oat milk", "eggs", "tea"]

    many = {"item": "candles", "also": [f"a long name of thing {number}" for number in range(9)]}
    asked = await _write(cottage, "todo_add", many)
    assert asked.envelope["say"] == "Shall I add 10 things to the shopping list?"


async def test_what_may_be_ticked_off_by_the_time_of_the_yes_is_named_in_the_question(
    cottage: Cottage, tmp_path: Path
) -> None:
    """The list is read again at the yes, and by then somebody may have put the jam on it."""
    off = {"item": "bread", "also": ["jam", "rum"]}
    asked = await _write(cottage, "todo_done", off)
    cottage.house.add_todo_item(SHOPPING, "jam")
    ticked = await _write(cottage, "todo_done", off, state=asked.state, confirm=True)
    again = await _write(cottage, "todo_done", off, state=asked.state, confirm=True)

    assert asked.envelope["say"] == "Shall I tick off bread, jam and rum on the shopping list?"
    assert ticked.outcome == ("partial", "some_calls_failed")
    assert ticked.envelope["say"] == "I ticked off 2 of 3 things. I can't find rum on the list."
    assert again.envelope["say"] == ticked.envelope["say"], "a yes whose answer was lost"
    assert _open(cottage, tmp_path) == []


async def test_the_answer_that_takes_the_place_of_a_question_ticks_nothing_off(
    cottage: Cottage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody said yes to it, whatever comes onto the list while it is worked out."""
    open_items = TodoHa.open_items

    async def then_somebody_adds_rum(facade: TodoHa, todo_list: EntityRef) -> tuple[TodoItem, ...]:
        found = await open_items(facade, todo_list)
        cottage.house.add_todo_item(SHOPPING, "rum")
        return found

    monkeypatch.setattr(TodoHa, "open_items", then_somebody_adds_rum)

    answered = await _write(cottage, "todo_done", {"item": "caviar", "also": ["rum"]})

    assert (answered.outcome, answered.state) == (("miss", "no_match"), None)
    assert answered.envelope["say"] == "I can't find caviar and rum on the list."
    assert _open(cottage, tmp_path) == ["Bread", "rum"]

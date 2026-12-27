"""`reach` and `lint` over a client that narrows itself: its `confirm` and its `routines`.

docs/CONTRACTS.md section 7. `reach` has to show what a routines list takes off a key, and that a
question takes off nothing. `lint` has to say what the server accepts and an owner did not mean.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import ClientConfirm, ClientEntry, RoutineId, Scope
from haso_house.testing import GOODNIGHT_SCRIPT, Elm, make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

GOLDEN_REACH = Path(__file__).parents[1] / "integration_core" / "golden" / "key_alone_reach.txt"
GOODNIGHT, WELCOME = RoutineId("goodnight"), RoutineId("welcome_home")
NO_ROUTINE = frozenset[RoutineId]()


def change(haso: CommandLine, client_id: str, **changed: Any) -> None:
    """Give one client of Elm Cottage's clients.yaml another entry, and leave the rest alone."""
    entries = tuple(
        ClientEntry(replace(entry.client, **changed), entry.keys)
        if entry.client.client_id == client_id
        else entry
        for entry in haso.clients.entries
    )
    haso.clients = replace(haso.clients, entries=entries)


def lines_of(text: str, client_id: str) -> list[str]:
    return [line for line in text.splitlines() if client_id in line]


# ------------------------------------------------------------------------------------------ reach


async def test_reach_shows_a_client_without_the_routines_its_list_leaves_out(
    haso: CommandLine,
) -> None:
    change(haso, "lounge-node", routines=frozenset({WELCOME}))

    ended = await haso("reach")

    golden = GOLDEN_REACH.read_text(encoding="utf-8").splitlines()
    gone = [line for line in golden if line not in ended.out.splitlines()]
    lost = [f"lounge-node {script} " for script in (Elm.fountain_off, Elm.goodnight)]
    assert [line for line in gone if line.startswith(tuple(lost))] == gone
    assert len(gone) == len(lost), "the two routines that are on the key alone in Elm Cottage"
    assert [line for line in ended.out.splitlines() if line not in golden] == []
    (lounge,) = lines_of(ended.err, "lounge-node")
    assert lounge.endswith("(no witness is set up); its only routines: welcome_home")


async def test_reach_says_of_a_question_that_it_is_asked_and_takes_no_line_away(
    haso: CommandLine,
) -> None:
    change(haso, "lounge-node", confirm=ClientConfirm.ROUTINES)
    change(haso, "kitchen-node", confirm=ClientConfirm.ALWAYS, routines=NO_ROUTINE)

    ended = await haso("reach")

    lounge = lines_of(ended.out, "lounge-node")
    assert lounge == lines_of(GOLDEN_REACH.read_text(encoding="utf-8"), "lounge-node")
    (asked_of_routines,) = lines_of(ended.err, "lounge-node")
    (asked_of_all,) = lines_of(ended.err, "kitchen-node")
    assert asked_of_routines.endswith("; it is asked first before every routine")
    assert asked_of_all.endswith("; it is asked first before everything; it has no routine")
    assert Elm.goodnight not in "\n".join(lines_of(ended.out, "kitchen-node"))


# ------------------------------------------------------------------------------------------- lint


async def test_lint_names_a_routine_of_a_list_that_policy_does_not_declare(
    haso: CommandLine,
) -> None:
    change(haso, "lounge-node", routines=frozenset({GOODNIGHT, RoutineId("godnight")}))

    ended = await haso("lint")

    clients = haso.root / "clients.yaml"
    assert ended.code == cli.EXIT_FINDINGS
    assert [line for line in ended.out.splitlines() if not line.startswith("warning: ")] == [
        f"{clients}: client lounge-node: routines godnight is not a routine of policy.yaml",
        "client lounge-node: its only routines: godnight, goodnight",
        "1 problem found: 4 clients, 23 references checked, 1 cover without a device class",
    ]


async def test_lint_shows_what_each_narrowed_client_is_held_to_before_its_summary(
    haso: CommandLine,
) -> None:
    *before, _ = (await haso("lint")).out.splitlines()
    change(haso, "lounge-node", confirm=ClientConfirm.ROUTINES, routines=frozenset({GOODNIGHT}))
    change(haso, "kitchen-node", confirm=ClientConfirm.ALWAYS)

    ended = await haso("lint")

    *found, kitchen, lounge, summary = ended.out.splitlines()
    assert ended.code == cli.EXIT_OK
    assert summary.startswith("no problems found")
    assert [kitchen, lounge] == [
        "client kitchen-node: it is asked first before everything",
        "client lounge-node: it is asked first before every routine; its only routines: goodnight",
    ]
    assert found == before  # it is no finding: neither key has anything wrong with it here


BUTTON = (
    "warning: client lounge-node: routines welcome_home needs the confirm button, and the client "
    "has no witness: it can never run it"
)
ROUTINES_ASK_NOTHING = "warning: client lounge-node: confirm: routines asks nothing"
NOTHING_TO_ASK = f"{ROUTINES_ASK_NOTHING}: it has no routine to run"
NO_SCOPE = "warning: client lounge-node: confirm asks nothing: the client holds neither house:act"
READS = frozenset({Scope.HOUSE_READ, Scope.NODE_SELF})
WRITES = READS | {Scope.HOUSEHOLD_WRITE}


@pytest.mark.parametrize(
    ("changed", "told"),
    [
        ({}, []),
        ({"confirm": ClientConfirm.ROUTINES}, []),
        ({"confirm": ClientConfirm.ALWAYS, "routines": frozenset({GOODNIGHT})}, []),
        ({"confirm": ClientConfirm.ALWAYS, "routines": NO_ROUTINE}, []),
        ({"routines": frozenset({GOODNIGHT, WELCOME})}, [BUTTON]),
        ({"confirm": ClientConfirm.ROUTINES, "routines": NO_ROUTINE}, [NOTHING_TO_ASK]),
        (
            {"confirm": ClientConfirm.ROUTINES, "scopes": READS},
            [f"{ROUTINES_ASK_NOTHING}: the client holds no house:act"],
        ),
        ({"confirm": ClientConfirm.ALWAYS, "scopes": READS}, [NO_SCOPE]),
        ({"confirm": ClientConfirm.ALWAYS, "scopes": WRITES}, []),
        (
            {"confirm": ClientConfirm.ROUTINES, "scopes": WRITES},
            [f"{ROUTINES_ASK_NOTHING}: the client holds no house:act"],
        ),
    ],
    ids=[
        "neither key",
        "routines asked about",
        "all asked about, one routine",
        "all asked about, no routine",
        "a routine that needs a button it has not got",
        "nothing to ask about",
        "routines asked about, by a key that only reads",
        "all asked about, by a key that only reads",
        "all asked about, and only household writes to ask about",
        "routines asked about, and only household writes",
    ],
)
async def test_lint_warns_of_what_an_entry_says_and_cannot_do_and_never_fails(
    haso: CommandLine, changed: dict[str, Any], told: list[str]
) -> None:
    change(haso, "lounge-node", **changed)

    ended = await haso("lint")

    about = [line for line in lines_of(ended.out, "lounge-node") if line.startswith("warning: ")]
    assert ended.code == cli.EXIT_OK
    assert len(about) == len(told)
    assert all(line.startswith(start) for line, start in zip(about, told, strict=True))


@pytest.mark.parametrize("client_id", ["lounge-node", "kitchen-node"])
async def test_a_label_on_a_listed_routines_script_counts_as_needing_the_button(
    haso: CommandLine, client_id: str
) -> None:
    """The label makes a key-alone routine a WITNESS one; the kitchen node has the button."""
    unique_id, labels = GOODNIGHT_SCRIPT.unique_id, {"haso_witness"}
    labelled = make_entity(Elm.goodnight, platform="script", unique_id=unique_id, labels=labels)
    haso.house.add_entity(labelled)
    change(haso, client_id, routines=frozenset({GOODNIGHT}))

    ended = await haso("lint")

    needing = [line for line in ended.out.splitlines() if "needs the confirm button" in line]
    assert ended.code == cli.EXIT_OK
    assert [client_id in line for line in needing] == ([True] if client_id == "lounge-node" else [])

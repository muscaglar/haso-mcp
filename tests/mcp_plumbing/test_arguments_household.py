"""The argument parsers of the household mount: what each one BUILDS from a call.

The sweep (test_arguments_sweep.py) holds them to what they refuse. A wrong default here is
silent: the assistant finds one note where the owner has five, and says so with confidence.
"""

from __future__ import annotations

import pytest

from haso_house.domain import MAX_NOTE_HITS, EntryPoint, InvalidValueError, NotesSearchRequest
from haso_mcp.arguments import (
    parse_notes_append,
    parse_notes_search,
    parse_todo_add,
    parse_todo_item,
)
from haso_mcp.schemas import TOOL_SCHEMAS
from tests.mcp_plumbing.documented_calls import documented


def test_notes_search_reads_the_documented_shape_and_defaults_to_every_hit_allowed() -> None:
    assert parse_notes_search(documented(EntryPoint.NOTES_SEARCH)) == NotesSearchRequest(
        "boiler service", limit=3
    )
    shortest = parse_notes_search({"query": "boiler"})

    assert shortest == NotesSearchRequest("boiler", limit=MAX_NOTE_HITS)
    assert shortest.limit == 5, "the default the published schema promises"
    assert TOOL_SCHEMAS[EntryPoint.NOTES_SEARCH]["properties"]["limit"]["default"] == 5  # type: ignore[index,call-overload]  # a JSON object


def test_a_blank_line_is_not_something_to_note_down() -> None:
    with pytest.raises(InvalidValueError, match="must not be blank"):
        parse_notes_append({"text": "   "})


@pytest.mark.parametrize("item", ["   ", "\x00\x1b"], ids=["spaces", "control-characters"])
def test_an_item_of_which_nothing_printable_is_left_is_blank(item: str) -> None:
    with pytest.raises(InvalidValueError, match="must not be blank") as refused:
        parse_todo_item({"item": item})
    assert refused.value.__context__ is None


def test_what_was_named_in_the_same_breath_is_an_item_of_its_own_each_one_clean_line() -> None:
    parsed = parse_todo_add({"item": "oat  milk", "also": ["eggs\n", "tea"], "list": "shopping"})

    assert parsed.items == ("oat milk", "eggs", "tea") and parsed.list_name == "shopping"
    assert parse_todo_add({"item": "eggs"}) == parse_todo_item({"item": "eggs"})


@pytest.mark.parametrize(
    "also",
    ["eggs", [""], ["\x00"], [1], ["x" * 201], ["x"] * 20, {"0": "eggs"}],
    ids=["a-string", "empty", "nothing-printable", "a-number", "too-long", "too-many", "an-object"],
)
def test_also_that_is_no_short_array_of_items_is_refused(also: object) -> None:
    with pytest.raises(InvalidValueError, match=r"also (must|must not)"):
        parse_todo_add({"item": "milk", "also": also})


def test_ticking_off_takes_one_item() -> None:
    with pytest.raises(InvalidValueError):
        parse_todo_item({"item": "milk", "also": ["eggs"]})

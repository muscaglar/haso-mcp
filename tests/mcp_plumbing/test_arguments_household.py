"""The argument parsers of the household mount: what each one BUILDS from a call.

The sweep (test_arguments_sweep.py) holds them to what they refuse. A wrong default here is
silent: the assistant finds one note where the owner has five, and says so with confidence.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    MAX_NOTE_HITS,
    EntryPoint,
    InvalidValueError,
    NotesSearchRequest,
    TodoItemRequest,
)
from haso_mcp.arguments import (
    parse_notes_append,
    parse_notes_read,
    parse_notes_search,
    parse_todo_item,
    parse_todo_list,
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


def test_a_note_id_and_a_line_to_note_down_are_handed_on_exactly_as_written() -> None:
    # The store decides whether an id names a note, and a line is kept as the person said it:
    # neither is trimmed, lower-cased or otherwise "tidied" on the way.
    assert parse_notes_read({"note_id": " House/Boiler.md "}) == " House/Boiler.md "
    assert parse_notes_append({"text": "  buy Oat milk "}) == "  buy Oat milk "


def test_a_blank_line_is_not_something_to_note_down() -> None:
    with pytest.raises(InvalidValueError, match="must not be blank"):
        parse_notes_append({"text": "   "})


def test_a_to_do_item_arrives_as_one_clean_line_and_no_list_means_the_default_list() -> None:
    assert parse_todo_list({}) is None and parse_todo_list({"list": "Jobs"}) == "Jobs"
    assert parse_todo_item(documented(EntryPoint.TODO_ADD)) == TodoItemRequest(
        "oat milk", "shopping"
    )
    # What goes to Home Assistant is one printable line: no line break, no escape sequence.
    dictated = parse_todo_item({"item": " Oat\tmilk\r\n\x1b[31m and \x00bread "})

    assert dictated == TodoItemRequest("Oat milk [31m and bread", None)


@pytest.mark.parametrize("item", ["   ", "\x00\x1b"], ids=["spaces", "control-characters"])
def test_an_item_of_which_nothing_printable_is_left_is_blank(item: str) -> None:
    with pytest.raises(InvalidValueError, match="must not be blank") as refused:
        parse_todo_item({"item": item})
    assert refused.value.__context__ is None

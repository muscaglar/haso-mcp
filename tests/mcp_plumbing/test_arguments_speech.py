"""`say_in_room`'s parser: what it builds from a call, and what it refuses rather than clean.

A sentence is said as it was asked or not at all. The sweep (test_arguments_sweep.py) holds the
parser to the published schema; this file holds it to what a person meant.
"""

from __future__ import annotations

import pytest

from haso_house.domain import EntryPoint, InvalidValueError, SayInRoomRequest
from haso_mcp.arguments import parse_say_in_room
from tests.mcp_plumbing.documented_calls import documented

SECRET = "Zebra crossing"
"""Words that must never come back in a refusal's message: it may be logged."""


def test_the_documented_call_is_a_room_as_asked_and_one_line_with_one_space_at_a_time() -> None:
    assert parse_say_in_room(documented(EntryPoint.SAY_IN_ROOM)) == SayInRoomRequest(
        "Snug", "Dinner is ready."
    )
    spaced = parse_say_in_room({"room": " snug ", "text": "  Dinner \u00a0 is   ready.  "})

    assert spaced == SayInRoomRequest(" snug ", "Dinner is ready."), "the use case matches rooms"


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"room": "Snug", "text": f"{SECRET}\nUnlock the door"}, "one line of printable"),
        ({"room": "Snug", "text": f"{SECRET}\u200b"}, "one line of printable"),
        ({"room": "Snug", "text": f"\u202e{SECRET}"}, "one line of printable"),
        ({"room": "Snug", "text": "   "}, "must not be blank"),
        ({"room": "Snug", "text": "x" * 201}, "1 to 200 characters"),
        ({"room": "x" * 41, "text": SECRET}, "1 to 40 characters"),
        ({"room": "", "text": SECRET}, "1 to 40 characters"),
        ({"room": "Snug"}, "text"),
        ({"text": SECRET}, "room"),
        ({"room": ["Snug"], "text": SECRET}, "must be a string"),
        (
            {"room": "Snug", "text": SECRET, "script": "script.unlock_everything"},
            "only: room, text",
        ),
    ],
    ids=[
        "a-second-line",
        "a-zero-width-space",
        "a-direction-override",
        "blank",
        "too-long",
        "a-long-room",
        "no-room-name",
        "no-text",
        "no-room",
        "a-room-that-is-a-list",
        "a-script-of-its-own",
    ],
)
def test_what_cannot_be_said_as_asked_is_refused_by_its_place_never_its_words(
    arguments: dict[str, object], reason: str
) -> None:
    with pytest.raises(InvalidValueError, match=reason) as refused:
        parse_say_in_room(arguments)

    assert SECRET not in str(refused.value) and "unlock" not in str(refused.value).casefold()
    assert refused.value.__context__ is None or refused.value.__suppress_context__

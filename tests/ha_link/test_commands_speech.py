"""The speech request on the wire: `script.turn_on` with two variables, and no reply to read.

UNVERIFIED against a real Home Assistant. What is assumed: `script.turn_on` takes `variables`
under `service_data`, starts the script and answers once it has STARTED, without waiting for it
to end; the result is `{"context": {...}}`, of which nothing is read.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    MAX_ROOM_NAME_LENGTH,
    MAX_SPOKEN_TEXT_LENGTH,
    EntityId,
    HaRequestKind,
    InvalidValueError,
    StartSpeechScript,
)
from haso_house.ha.commands import decode, encode

SPEAKER = EntityId("script.speak_in_room")


def test_the_request_is_one_service_call_whose_domain_and_service_are_written_here() -> None:
    (frame,) = encode(StartSpeechScript(SPEAKER, "Snug", "Dinner is ready."))

    assert frame == {
        "type": "call_service",
        "domain": "script",
        "service": "turn_on",
        "target": {"entity_id": ["script.speak_in_room"]},
        "service_data": {"variables": {"room": "Snug", "message": "Dinner is ready."}},
    }
    assert "return_response" not in frame, "started, never waited for"
    assert StartSpeechScript.kind is HaRequestKind.SPEECH


@pytest.mark.parametrize(
    "entity_id", ["light.kitchen_ceiling", "lock.front_door", "scene.date_night", "scripts.x"]
)
def test_no_request_can_be_aimed_at_anything_but_a_script(entity_id: str) -> None:
    with pytest.raises(InvalidValueError):
        StartSpeechScript(EntityId(entity_id), "Snug", "Dinner is ready.")


@pytest.mark.parametrize(
    ("room", "message"),
    [
        ("Snug", ""),
        ("Snug", "two\nlines"),
        ("Snug", " padded"),
        ("Snug", "x" * (MAX_SPOKEN_TEXT_LENGTH + 1)),
        ("", "Dinner is ready."),
        ("Two\nlines", "Dinner is ready."),
        ("x" * (MAX_ROOM_NAME_LENGTH + 1), "Dinner is ready."),
    ],
)
def test_a_room_or_a_message_that_is_not_one_clean_line_is_never_sent(
    room: str, message: str
) -> None:
    with pytest.raises(InvalidValueError):
        StartSpeechScript(SPEAKER, room, message)


def test_there_is_no_reply_to_read() -> None:
    request = StartSpeechScript(SPEAKER, "Snug", "Dinner is ready.")

    assert decode(request, [{"context": {"id": "01J"}}]) is None
    assert decode(request, [None]) is None

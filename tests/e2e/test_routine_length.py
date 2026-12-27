"""A routine for a length of time, through the REAL server: "turn off the fountain for six hours".

docs/CONTRACTS.md section 3.1 (`for_minutes`) and section 8 (`routines[].length`). The minutes
reach the owner's script as its variable, the reply says until when, a yes is bound to the length
it was given for, and a length the routine does not take is refused in words, with nothing run.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import AuditKind, EntryPoint
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    elm_policy,
)
from tests.e2e.harness import OPERATOR, Cottage, open_cottage, turn
from tests.e2e.test_spoken_routines import ran, said, scripts_run

FOUNTAIN = "fountain_off"
UNTIL_TWO = "The fountain is off until two o'clock in the afternoon."
LIMITS = "I can do that for between fifteen minutes and a day."


def off_for(minutes: Any = None, key: str = "turn-1", **more: Any) -> dict[str, Any]:
    """The arguments of one `run_routine` call for the fountain, with a length or without."""
    length = {} if minutes is None else {"for_minutes": minutes}
    return {"routine": FOUNTAIN, "idempotency_key": key, **length, **more}


def handed(cottage: Cottage) -> list[dict[str, Any]]:
    """What each script was turned on with, in order."""
    return [dict(call.data) for call in cottage.link.service_calls]


def lasting(minutes: int, say: str, *, replayed: bool = False) -> dict[str, Any]:
    """The WHOLE envelope of a run with a length."""
    envelope = ran(FOUNTAIN, say, replayed=replayed)
    return {**envelope, "detail": {**envelope["detail"], "for_minutes": minutes}}


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_routine", off_for(360)),
        ("handle_utterance", said("Turn off the fountain for the next six hours, please.")),
        ("handle_utterance", said("CAN YOU TURN OFF THE FOUNTAIN FOR 6 HOURS?")),
    ],
    ids=["run_routine", "a sentence", "shouted, in digits"],
)
async def test_the_script_is_handed_the_minutes_and_the_reply_says_until_when(
    cottage: Cottage, tool: str, arguments: dict[str, Any]
) -> None:
    done = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=turn("lounge-s1"))
    again = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=turn("lounge-s1"))

    assert done.envelope == lasting(360, UNTIL_TWO)
    assert again.envelope == lasting(360, UNTIL_TWO, replayed=True)
    assert (scripts_run(cottage), handed(cottage)) == ([Elm.fountain_off], [{"minutes": 360}])
    for kind in (AuditKind.DECISION, AuditKind.EXECUTION):
        (kept,) = cottage.records(kind)
        assert (kept.tool, kept.for_minutes) == (EntryPoint.RUN_ROUTINE, 360)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("run_routine", off_for()), ("handle_utterance", said("turn off the fountain"))],
    ids=["run_routine", "a sentence"],
)
async def test_with_no_length_it_is_the_routine_it_always_was(
    cottage: Cottage, tool: str, arguments: dict[str, Any]
) -> None:
    done = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=turn("lounge-s1"))

    assert done.envelope == ran(FOUNTAIN, "The fountain is off until the morning.")
    assert handed(cottage) == [{}]
    assert [kept.for_minutes for kept in cottage.records(AuditKind.EXECUTION)] == [None]


@pytest.mark.parametrize(
    ("tool", "arguments", "say"),
    [
        ("run_routine", off_for(5), LIMITS),
        ("run_routine", off_for(1441), LIMITS),
        ("run_routine", off_for(5, dry_run=True), None),
        ("handle_utterance", said("turn off the fountain for two weeks"), LIMITS),
        ("handle_utterance", said("turn off the fountain for five minutes"), LIMITS),
        (
            "run_routine",
            {"routine": "goodnight", "idempotency_key": "turn-1", "for_minutes": 60},
            "I can't do that for a length of time.",
        ),
    ],
    ids=["too short", "too long", "a dry run", "two weeks, said", "too short, said", "takes none"],
)
async def test_a_length_the_routine_does_not_take_is_refused_in_words_and_nothing_runs(
    cottage: Cottage, tool: str, arguments: dict[str, Any], say: str | None
) -> None:
    refused = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=turn("lounge-s1"))

    assert refused.outcome == ("refused", "length_not_allowed")
    assert refused.envelope.get("say") == say, "a dry run is judged the same, and says nothing"
    assert handed(cottage) == []


@pytest.mark.parametrize("value", [0, -15, 21600, 90.5, None, True, "360"])
async def test_what_is_no_number_of_minutes_is_an_unusable_request_and_never_a_plain_run(
    cottage: Cottage, value: object
) -> None:
    arguments = {**off_for(), "for_minutes": value}

    refused = await cottage.call(LOUNGE_NODE_KEY, "run_routine", arguments, claims=turn("l"))

    assert refused.outcome == ("refused", "invalid_arguments")
    assert handed(cottage) == []


async def test_one_key_for_two_lengths_is_a_conflict_and_runs_once(cottage: Cottage) -> None:
    first = await cottage.call(LOUNGE_NODE_KEY, "run_routine", off_for(360), claims=turn("l"))
    other = await cottage.call(LOUNGE_NODE_KEY, "run_routine", off_for(720), claims=turn("l"))

    assert first.outcome == ("ok", None)
    assert other.outcome == ("refused", "idempotency_conflict")
    assert handed(cottage) == [{"minutes": 360}]


async def test_a_yes_for_six_hours_opens_neither_twelve_nor_no_length_at_all(
    cottage: Cottage,
) -> None:
    claims = turn("lounge-s1", wake_word=False)

    async def ask() -> Any:
        return await cottage.call(LOUNGE_NODE_KEY, "run_routine", off_for(360), claims=claims)

    async def yes(minutes: int | None, state: Any) -> Any:
        return await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", off_for(minutes), claims=claims, state=state,
            confirm=True,
        )  # fmt: skip

    asked = await ask()
    twelve = await yes(720, asked.state)
    asked_again = await ask()
    none = await yes(None, asked_again.state)
    nothing_yet = handed(cottage)
    six = await yes(360, (await ask()).state)

    assert asked.envelope["say"] == "That's for six hours. Shall I go ahead?"
    for other in (twelve, none):  # what the round hands back is sealed to its own arguments
        assert (other.message or {})["error"]["data"] == {"reason": "invalid_request_state"}
    assert nothing_yet == []
    assert six.envelope == lasting(360, UNTIL_TWO)
    assert handed(cottage) == [{"minutes": 360}]


async def test_a_session_that_read_untrusted_words_is_refused_whatever_the_length(
    cottage: Cottage,
) -> None:
    tainted = turn("lounge-s1", tainted=True)
    sentence = said("turn off the fountain for six hours", "turn-2")

    called = await cottage.call(LOUNGE_NODE_KEY, "run_routine", off_for(360), claims=tainted)
    heard = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", sentence, claims=tainted)

    assert called.outcome == heard.outcome == ("refused", "tainted_session")
    assert handed(cottage) == []


async def test_with_the_button_owed_the_press_is_for_the_length_that_was_said() -> None:
    policy = elm_policy()
    routines = tuple(
        replace(each, key_alone=each.key_alone and each.routine_id != FOUNTAIN)
        for each in policy.routines
    )
    async with open_cottage(policy=replace(policy, routines=routines)) as cottage:
        asked = await cottage.call(KITCHEN_NODE_KEY, "run_routine", off_for(90))
        pressed = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, off_for(90), asked.state, Elm.kitchen_button, tool="run_routine"
        )

        assert asked.outcome == ("needs_confirmation", "witness_required")
        assert asked.envelope["say"] == (
            "Press the confirm button to run fountain off for an hour and a half."
        )
        assert pressed.outcome == ("ok", None)
        assert handed(cottage) == [{"minutes": 90}]


async def test_an_operator_is_told_the_length_a_sentence_comes_to(cottage: Cottage) -> None:
    async def explain(sentence: str) -> Any:
        return await cottage.call(
            LAPTOP_KEY,
            "policy_explain",
            {"client": "lounge-node", "utterance": sentence},
            mount=OPERATOR,
        )

    six = await explain("turn off the fountain for six hours")
    weeks = await explain("turn off the fountain for two weeks")
    plain = await explain("turn off the fountain")

    assert (six.detail["routine"], six.detail["for_minutes"]) == (FOUNTAIN, 360)
    assert six.detail["outcome"] == "approved"
    assert (weeks.detail["for_minutes"], weeks.detail["reason"]) == (20160, "length_not_allowed")
    assert "for_minutes" not in plain.detail
    assert handed(cottage) == []

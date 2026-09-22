"""Several requests in a row, as a person in the house makes them, through the REAL server.

Each scenario failed in use although every single call was answered correctly: the trouble was in
what one request left behind for the next. They run on `tests.e2e.harness`, so the limiter, the
challenge book, the witness, the engine and the executor are the production ones.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import (
    AuditKind,
    CallService,
    DecisionOutcome,
    EntityId,
    Recognition,
    RecognitionSource,
)
from haso_house.ports import HaRequestFailedError
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY, Elm, FakeHouse
from haso_house.usecases.undo import UNDONE, UNDONE_WITHIN_BOUNDS
from tests.e2e.harness import LONG_POLL_S, Cottage, act, open_cottage, turn

LIGHT = Elm.kitchen_ceiling
TABLE = EntityId("light.kitchen_table")
BLIND = Elm.lounge_blind
NO_WAKE_WORD = turn(wake_word=False)
"""A follow-up, a barge-in or a typed line: policy asks "shall I go ahead?" before each action."""


async def _ask(cottage: Cottage, number: int) -> tuple[dict[str, Any], str | None]:
    """Ask for the light to be flipped, a minute after the last time; the question comes back."""
    await cottage.clock.advance(60.0)
    arguments = act("turn_off" if number % 2 else "turn_on", key=f"turn-{number}", ids=[LIGHT])
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", arguments, claims=NO_WAKE_WORD)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required"), number
    return arguments, asked.state


async def test_a_person_who_says_yes_each_time_is_never_refused_for_saying_yes() -> None:
    async with open_cottage() as cottage:
        for number in range(8):
            arguments, state = await _ask(cottage, number)
            done = await cottage.call(
                KITCHEN_NODE_KEY, "act", arguments, claims=NO_WAKE_WORD, state=state, confirm=True
            )

            assert done.outcome == ("ok", None), f"action {number + 1} of 8 in eight minutes"
            assert cottage.state_of(LIGHT) == ("off" if number % 2 else "on")


@pytest.mark.parametrize("answer", [None, False], ids=["never_answered", "declined"])
async def test_questions_nobody_says_yes_to_still_run_into_the_mint_cap(
    answer: bool | None,
) -> None:
    async with open_cottage() as cottage:
        for number in range(6):
            arguments, state = await _ask(cottage, number)
            if answer is not None:
                await cottage.call(
                    KITCHEN_NODE_KEY,
                    "act",
                    arguments,
                    claims=NO_WAKE_WORD,
                    state=state,
                    confirm=answer,
                )

        await cottage.clock.advance(60.0)
        seventh = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", key="turn-7", ids=[LIGHT]), claims=NO_WAKE_WORD
        )

        assert seventh.outcome == ("refused", "challenge_mint_limited")
        assert cottage.state_of(LIGHT) == "off"


async def test_a_dead_lamp_is_a_failed_target_and_undo_puts_back_only_what_changed() -> None:
    async with open_cottage() as cottage:
        cottage.house.set_state(TABLE, "unavailable")  # switched off at the wall
        await cottage.clock.settle()

        both = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[LIGHT, TABLE]))

        assert both.outcome == ("partial", "some_calls_failed")
        assert (both.detail["changed"], both.detail["failed"]) == ([LIGHT], [TABLE])
        assert cottage.records(AuditKind.EXECUTION)[-1].failed_ids == (TABLE,)

        undone = await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

        assert undone.outcome == ("ok", None), "the lamp that did change can be put back"
        assert (cottage.state_of(LIGHT), cottage.state_of(TABLE)) == ("off", "unavailable")
        assert [call.entity_ids for call in cottage.link.service_calls] == [(LIGHT,), (LIGHT,)]

        alone = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", key="turn-2", ids=[TABLE])
        )

        assert alone.outcome == ("unavailable", "execution_failed")
        assert alone.envelope["say"], "a lamp that stays dark is never a silent success"


def _two_sentences(house: FakeHouse) -> None:
    for text, light in (("kitchen light on", LIGHT), ("and the one over the table", TABLE)):
        heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(light,))
        house.script_sentence(text, heard)


async def test_a_sentence_done_in_silence_tells_the_node_what_it_did_and_a_dead_lamp_speaks() -> (
    None
):
    # A complete success is SILENT by contract, so `detail` is all a voice node gets to write
    # "it was done" into its history; without it the chat model does the same thing again. A lamp
    # that stays dark is the opposite case: the person must hear about it.
    async with open_cottage(_two_sentences) as cottage:
        cottage.house.set_state(TABLE, "unavailable")  # switched off at the wall
        await cottage.clock.settle()

        done = await cottage.call(
            KITCHEN_NODE_KEY,
            "handle_utterance",
            {"text": "kitchen light on", "idempotency_key": "s-1"},
        )
        dark = await cottage.call(
            KITCHEN_NODE_KEY,
            "handle_utterance",
            {"text": "and the one over the table", "idempotency_key": "s-2"},
        )

        assert done.outcome == ("ok", None)
        assert "say" not in done.envelope
        assert (done.detail["intent"], done.detail["changed"]) == ("HassTurnOn", [LIGHT])
        assert dark.outcome == ("unavailable", "execution_failed")
        assert dark.envelope["say"] == "I tried, but it didn't respond."
        assert (cottage.state_of(LIGHT), cottage.state_of(TABLE)) == ("on", "unavailable")


@pytest.mark.parametrize(
    ("the_script_answers", "outcome", "say"),
    [
        (True, ("ok", None), "Good night."),
        (False, ("unavailable", "execution_failed"), "I tried, but it didn't respond."),
    ],
    ids=["it ran", "Home Assistant refused the script"],
)
async def test_good_night_is_said_only_when_the_routine_really_ran(
    the_script_answers: bool, outcome: tuple[str, str | None], say: str
) -> None:
    # The sentence comes from policy.yaml, through the container, the use case and the envelope:
    # "Good night." for a routine that did not run tells a person the house is shut for the night.
    async with open_cottage() as cottage:
        if not the_script_answers:
            cottage.link.fail_next(CallService, HaRequestFailedError("unknown_error"))

        answer = await cottage.call(
            KITCHEN_NODE_KEY, "run_routine", {"routine": "goodnight", "idempotency_key": "night-1"}
        )

        assert answer.outcome == outcome
        assert answer.envelope["say"] == say
        assert [call.entity_ids for call in cottage.link.service_calls] == (
            [(Elm.goodnight,)] if the_script_answers else []
        )


def _reading(cottage: Cottage, entity_id: EntityId, attribute: str) -> object:
    state = cottage.house.state_of(entity_id)
    assert state is not None
    return state.attributes[attribute]


@pytest.mark.parametrize(
    ("key", "entity_id", "state", "attribute", "at_the_wall", "asked", "put_back", "say"),
    [
        (
            LOUNGE_NODE_KEY,
            Elm.lounge_thermostat,
            "heat",
            "temperature",
            22.5,
            ("set_temperature", 19),
            21.0,
            UNDONE_WITHIN_BOUNDS,
        ),
        (
            KITCHEN_NODE_KEY,
            Elm.kitchen_speaker,
            "playing",
            "volume_level",
            0.55,
            ("set_volume", 20),
            0.4,
            UNDONE_WITHIN_BOUNDS,
        ),
        (
            LOUNGE_NODE_KEY,
            Elm.lounge_thermostat,
            "heat",
            "temperature",
            20.0,
            ("set_temperature", 19),
            20.0,
            UNDONE,
        ),
    ],
    ids=["set-point above the clamp", "volume above the ceiling", "set-point inside the clamp"],
)
async def test_undo_says_undone_only_when_the_old_value_is_back(
    key: str,
    entity_id: EntityId,
    state: str,
    attribute: str,
    at_the_wall: float,
    asked: tuple[str, int],
    put_back: float,
    say: str,
) -> None:
    async with open_cottage() as cottage:
        if attribute == "temperature":
            cottage.house.set_state(entity_id, state, temperature=at_the_wall)
        else:
            cottage.house.set_state(entity_id, state, volume_level=at_the_wall)
        await cottage.clock.settle()
        action, value = asked
        changed = await cottage.call(key, "act", act(action, value=value, ids=[entity_id]))
        assert changed.outcome == ("ok", None)

        undone = await cottage.call(key, "undo", {"idempotency_key": "undo-1"})

        assert _reading(cottage, entity_id, attribute) == put_back
        assert undone.envelope["say"] == say
        if put_back == at_the_wall:
            assert undone.outcome == ("ok", None)
        else:  # the clamp bounded the inverse too: the old value is NOT back, and it says so
            assert undone.outcome == ("partial", "some_calls_failed")
            assert undone.detail["failed"] == []
            assert undone.detail["changed"] == [entity_id]


async def test_the_trail_says_what_was_asked_of_a_blind_that_nobody_confirmed() -> None:
    async with open_cottage() as cottage:
        opening = await cottage.call(KITCHEN_NODE_KEY, "act", act("open", key="b-1", ids=[BLIND]))
        await cottage.clock.advance(46.0)  # nobody pressed: the challenge expired
        closing = await cottage.call(KITCHEN_NODE_KEY, "act", act("close", key="b-2", ids=[BLIND]))

        assert opening.outcome == closing.outcome == ("needs_confirmation", "witness_required")
        decisions = cottage.records(AuditKind.DECISION)
        assert [d.outcome for d in decisions] == [DecisionOutcome.NEEDS_CONFIRMATION] * 2
        assert [d.services for d in decisions] == [("cover.open_cover",), ("cover.close_cover",)]
        # Nothing ran, so the decision records are all the trail will ever say about it.
        assert cottage.records(AuditKind.EXECUTION) == []


@pytest.mark.xfail(
    strict=True,
    reason="OPEN: a press within ten seconds of the button's last release is still dropped in "
    "silence. Either the settle floor of the witness shrinks, or the held round says so: both "
    "are the owner's call (docs/CONTRACTS.md section 5).",
)
async def test_a_second_witness_action_right_after_the_first_takes_its_own_press() -> None:
    open_it, close_it = act("open", key="b-1", ids=[BLIND]), act("close", key="b-2", ids=[BLIND])
    async with open_cottage() as cottage:
        first = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)
        waiting = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", open_it, state=first.state))
        await cottage.clock.settle()
        await cottage.press(Elm.kitchen_button)
        assert (await cottage.finish(waiting)).outcome == ("ok", None)
        assert cottage.state_of(BLIND) == "open"

        await cottage.clock.advance(5.0)  # the documented `delayed_off` lets the button go
        cottage.house.release(Elm.kitchen_button)
        await cottage.clock.advance(2.0)  # "and close it again"
        second = await cottage.call(KITCHEN_NODE_KEY, "act", close_it)
        waiting = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", close_it, state=second.state))
        await cottage.clock.advance(3.0)  # the prompt is spoken
        await cottage.press(Elm.kitchen_button)  # six seconds after the button fell back to off
        closed = await cottage.finish(waiting, after_s=LONG_POLL_S)

        assert closed.outcome == ("ok", None), "the press was thrown away and nobody was told"
        assert cottage.state_of(BLIND) == "closed"


async def _open_the_blind_and_lose_the_answer(cottage: Cottage, open_it: dict[str, Any]) -> int:
    """A WITNESS action, confirmed by a press, that RAN; its final answer never reached the node."""
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)
    done = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, open_it, asked.state, Elm.kitchen_button
    )
    assert done.outcome == ("ok", None)
    assert cottage.state_of(BLIND) == "open"
    await cottage.clock.advance(5.0)  # the documented `delayed_off` lets the button go
    cottage.house.release(Elm.kitchen_button)
    await cottage.clock.advance(15.0)  # the node's request timed out; it starts over
    return len(cottage.link.service_calls)


@pytest.mark.xfail(
    strict=True,
    reason="BUG: docs/CONTRACTS.md section 3 promises that the same client, key and arguments "
    "within 60 seconds return the stored result and call nothing. For an action that needed a "
    "confirmation the path never gets that far: `_decide` in usecases/actuation.py asks policy "
    "first, policy wants a confirmation again, and `_open_challenge` mints a NEW challenge "
    "before the executor's replay memory is ever looked at. The person is asked to press the "
    "button for something that is already done.",
)
async def test_a_confirmed_action_whose_answer_was_lost_is_answered_from_memory() -> None:
    open_it = act("open", key="blind-1", ids=[BLIND])
    async with open_cottage() as cottage:
        ran = await _open_the_blind_and_lose_the_answer(cottage, open_it)

        again = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)  # same key, no state

        assert again.outcome == ("ok", None), "asked to confirm what has already been done"
        assert again.detail["replayed"] is True
        assert len(cottage.link.service_calls) == ran


async def test_however_a_lost_answer_is_asked_for_again_the_action_does_not_run_twice() -> None:
    # What holds today, whichever way the re-sent call is answered: inside the replay window a
    # second press confirms a run the executor REPLAYS. For a script or a relative action (next
    # track, volume up) a second run is a second action somebody hears.
    open_it = act("open", key="blind-1", ids=[BLIND])
    async with open_cottage() as cottage:
        ran = await _open_the_blind_and_lose_the_answer(cottage, open_it)

        again = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)
        if again.state is not None:  # today it asks for the button again
            again = await cottage.retry_while_pressing(
                KITCHEN_NODE_KEY, open_it, again.state, Elm.kitchen_button
            )

        assert again.outcome == ("ok", None)
        assert again.detail["replayed"] is True
        assert len(cottage.link.service_calls) == ran
        assert len(cottage.records(AuditKind.EXECUTION)) == 1

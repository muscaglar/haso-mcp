"""Several requests in a row, as a person in the house makes them, through the REAL server.

Each scenario failed in use although every single call was answered correctly: the trouble was in
what one request left behind for the next. They run on `tests.e2e.harness`, so the limiter, the
challenge book, the witness, the engine and the executor are the production ones.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    PRESS_ONCE_MORE,
    AuditKind,
    CallService,
    DecisionOutcome,
    EntityId,
    EventOrigin,
    Recognition,
    RecognitionSource,
)
from haso_house.ports import EvidenceVerdict, HaRequestFailedError
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    kitchen_node,
)
from haso_house.usecases.undo import UNDONE, UNDONE_WITHIN_BOUNDS
from tests.e2e.harness import (
    LONG_POLL_S,
    Answer,
    Cottage,
    act,
    edited_clients,
    open_cottage,
    turn,
)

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


async def test_a_lamp_with_no_state_yet_does_not_keep_the_others_from_being_put_back() -> None:
    # Home Assistant has started, and the integration of the lamp has not loaded yet.
    async with open_cottage(lambda house: house.lose_state(TABLE)) as cottage:
        both = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[LIGHT, TABLE]))
        undone = await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

        assert (both.detail["changed"], both.detail["failed"]) == ([LIGHT], [TABLE])
        assert undone.outcome == ("ok", None)
        assert cottage.state_of(LIGHT) == "off"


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


async def test_a_confirmed_action_whose_answer_was_lost_is_answered_from_memory() -> None:
    open_it = act("open", key="blind-1", ids=[BLIND])
    async with open_cottage() as cottage:
        ran = await _open_the_blind_and_lose_the_answer(cottage, open_it)

        again = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)  # same key, no state

        assert again.outcome == ("ok", None), "asked to confirm what has already been done"
        assert again.detail["replayed"] is True
        assert len(cottage.link.service_calls) == ran


async def test_however_a_lost_answer_is_asked_for_again_the_action_does_not_run_twice() -> None:
    # Whichever way the re-sent call is answered (from the answer memory, or, had that lost it,
    # after a second press that confirms a run the executor REPLAYS), nothing runs twice. For a
    # script or a relative action (next track, volume up) a second run is one somebody hears.
    open_it = act("open", key="blind-1", ids=[BLIND])
    async with open_cottage() as cottage:
        ran = await _open_the_blind_and_lose_the_answer(cottage, open_it)

        again = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)
        if again.state is not None:  # only a memory that lost the answer asks again
            again = await cottage.retry_while_pressing(
                KITCHEN_NODE_KEY, open_it, again.state, Elm.kitchen_button
            )

        assert again.outcome == ("ok", None)
        assert again.detail["replayed"] is True
        assert len(cottage.link.service_calls) == ran
        assert len(cottage.records(AuditKind.EXECUTION)) == 1


# ------------------------------------------------------------------------------------------------
# The witness button, as a person's finger meets it: the two-second debounce and "Press once more."
# ------------------------------------------------------------------------------------------------

BUTTON = Elm.kitchen_button
OPEN_IT, CLOSE_IT = act("open", key="b-1", ids=[BLIND]), act("close", key="b-2", ids=[BLIND])
WAITING = ("needs_confirmation", "witness_required")


async def _asked(cottage: Cottage, arguments: dict[str, Any]) -> Answer:
    """The first round of a WITNESS action: the prompt, and the state to retry with."""
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", arguments)
    assert asked.outcome == WAITING
    return asked


async def _held_round(cottage: Cottage, arguments: dict[str, Any], state: str | None) -> Answer:
    """One retry that nobody confirms: the server holds it, then answers "not yet"."""
    waiting = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", arguments, state=state))
    return await cottage.finish(waiting, after_s=LONG_POLL_S)


async def _let_go(cottage: Cottage, after_s: float) -> None:
    await cottage.clock.advance(after_s)
    cottage.house.release(BUTTON)
    await cottage.clock.settle()


def _debounced(cottage: Cottage) -> float:
    return cottage.telemetry.evidence_verdicts(EvidenceVerdict.DEBOUNCED)


async def test_two_witness_actions_with_presses_three_seconds_apart_are_each_confirmed() -> None:
    async with open_cottage() as cottage:
        first = await _asked(cottage, OPEN_IT)
        opened = await cottage.retry_while_pressing(KITCHEN_NODE_KEY, OPEN_IT, first.state, BUTTON)
        await _let_go(cottage, 0.5)  # a button with a short hold time

        second = await _asked(cottage, CLOSE_IT)
        waiting = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", CLOSE_IT, state=second.state))
        await cottage.clock.advance(1.5)
        await cottage.press(BUTTON)  # three seconds after the first press, 2.5 s after it let go
        closed = await cottage.finish(waiting)

        assert (opened.outcome, closed.outcome) == (("ok", None), ("ok", None))
        assert cottage.state_of(BLIND) == "closed"
        # Each by its OWN edge: two executions, each naming the press that unlocked it.
        unlocked = [r.evidence_entity for r in cottage.records(AuditKind.EXECUTION)]
        assert unlocked == [BUTTON, BUTTON]
        assert _debounced(cottage) == 0


async def test_a_bounce_confirms_the_challenge_it_was_pressed_for_and_never_a_second() -> None:
    async with open_cottage() as cottage:
        first = await _asked(cottage, OPEN_IT)
        opened = await cottage.retry_while_pressing(KITCHEN_NODE_KEY, OPEN_IT, first.state, BUTTON)
        second = await _asked(cottage, CLOSE_IT)  # minted BEFORE the contact bounces
        await _let_go(cottage, 0.1)
        waiting = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", CLOSE_IT, state=second.state))
        await cottage.clock.advance(0.1)
        cottage.house.press(BUTTON)  # the second edge, 200 ms after the first, 100 ms after `off`
        told = await cottage.finish(waiting)  # it is answered at once: the round does not sit out

        assert opened.outcome == ("ok", None)
        assert told.outcome == WAITING, (
            "after the mint, local, a real edge: ONLY the debounce stops it"
        )
        assert told.envelope["say"] == PRESS_ONCE_MORE
        assert cottage.state_of(BLIND) == "open"
        assert len(cottage.records(AuditKind.EXECUTION)) == 1
        assert _debounced(cottage) == 1


async def test_press_once_more_is_said_once_and_the_challenge_it_kept_open_still_confirms() -> None:
    async with open_cottage() as cottage:
        first = await _asked(cottage, OPEN_IT)
        await cottage.retry_while_pressing(KITCHEN_NODE_KEY, OPEN_IT, first.state, BUTTON)
        second = await _asked(cottage, CLOSE_IT)
        says = [second.envelope["say"]]
        for _ in range(2):  # two presses in a row that come too soon
            await _let_go(cottage, 0.1)
            waiting = cottage.begin(
                cottage.call(KITCHEN_NODE_KEY, "act", CLOSE_IT, state=second.state)
            )
            await cottage.clock.advance(0.5)
            cottage.house.press(BUTTON)
            second = await cottage.finish(waiting, after_s=LONG_POLL_S)
            says.append(second.envelope["say"])
        await _let_go(cottage, 0.1)
        await cottage.clock.advance(2.0)
        closed = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, CLOSE_IT, second.state, BUTTON
        )

        prompt = says[0]
        assert prompt != PRESS_ONCE_MORE
        assert says == [prompt, PRESS_ONCE_MORE, prompt], "said ONCE in the life of a challenge"
        assert second.detail["expires_in_s"] < 45, "the deadline did not move"
        assert closed.outcome == ("ok", None)
        assert cottage.state_of(BLIND) == "closed"


async def _too_soon_and(cottage: Cottage, **how: Any) -> None:
    """A press 500 ms after the button let go, with whatever else is wrong with it."""
    await _let_go(cottage, 0.1)
    await cottage.clock.advance(0.5)
    cottage.house.press(BUTTON, **how)
    await cottage.clock.settle()


async def test_what_the_debounce_is_not_alone_in_rejecting_is_never_answered_in_words() -> None:
    async with open_cottage() as cottage:
        first = await _asked(cottage, OPEN_IT)
        await cottage.retry_while_pressing(KITCHEN_NODE_KEY, OPEN_IT, first.state, BUTTON)

        await _too_soon_and(cottage)  # too soon, and BEFORE the mint: pressed for nothing
        second = await _asked(cottage, CLOSE_IT)
        before_the_mint = await _held_round(cottage, CLOSE_IT, second.state)
        await _too_soon_and(cottage, origin=EventOrigin.REMOTE)  # too soon, and forged
        forged = await _held_round(cottage, CLOSE_IT, before_the_mint.state)
        cottage.house.set_state(Elm.kitchen_ceiling, "on")  # an edge, of another entity
        await cottage.clock.settle()
        not_mine = await _held_round(cottage, CLOSE_IT, forged.state)

        prompt = second.envelope["say"]
        assert [a.outcome for a in (before_the_mint, forged, not_mine)] == [WAITING] * 3
        assert [a.envelope["say"] for a in (before_the_mint, forged, not_mine)] == [prompt] * 3
        assert cottage.state_of(BLIND) == "open"


async def test_a_button_held_for_minutes_confirms_nothing_new() -> None:
    async with open_cottage() as cottage:
        first = await _asked(cottage, OPEN_IT)
        await cottage.retry_while_pressing(KITCHEN_NODE_KEY, OPEN_IT, first.state, BUTTON)
        await cottage.clock.advance(180.0)  # something leans on it

        second = await _asked(cottage, CLOSE_IT)
        cottage.house.set_state(BUTTON, "on", battery=80)  # it reports `on` once more
        still = await _held_round(cottage, CLOSE_IT, second.state)

        assert still.outcome == WAITING
        assert still.envelope["say"] == second.envelope["say"], "no edge: nothing to press again"
        assert cottage.state_of(BLIND) == "open"
        assert len(cottage.records(AuditKind.EXECUTION)) == 1


# ------------------------------------------------------------------------------------------------
# An answer that was lost on its way, and the same call sent again (docs/CONTRACTS.md section 3).
# ------------------------------------------------------------------------------------------------

SPEAKER = Elm.kitchen_speaker
PAUSE = act("media_pause", key="pause-1", ids=[SPEAKER])
ACTS_IN_A_MINUTE = 30
"""`act_per_minute` of every Elm Cottage client: the documented default."""


async def _pause_after_a_yes(cottage: Cottage) -> Answer:
    """A SOFT-confirmed pause (the turn had no wake word) that RAN; its answer never arrived."""
    cottage.house.set_state(SPEAKER, "playing")
    await cottage.clock.settle()
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", PAUSE, claims=NO_WAKE_WORD)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required")
    done = await cottage.call(
        KITCHEN_NODE_KEY, "act", PAUSE, claims=NO_WAKE_WORD, state=asked.state, confirm=True
    )
    assert (done.outcome, cottage.state_of(SPEAKER)) == (("ok", None), "paused")
    return done


async def test_a_soft_confirmed_pause_sent_again_is_not_asked_about_and_stays_paused() -> None:
    async with open_cottage() as cottage:
        done = await _pause_after_a_yes(cottage)
        ran = len(cottage.link.service_calls)

        again = await cottage.call(KITCHEN_NODE_KEY, "act", PAUSE, claims=NO_WAKE_WORD)

        assert again.state is None, "asked to say yes to something that is done"
        assert again.outcome == ("ok", None)
        assert again.detail == done.detail | {"replayed": True}
        assert (cottage.state_of(SPEAKER), len(cottage.link.service_calls)) == ("paused", ran)
        # The trail: ONE decision that ran, one execution, and the repeat's own call, marked.
        assert len(cottage.records(AuditKind.EXECUTION)) == 1
        assert [d.outcome for d in cottage.records(AuditKind.DECISION)].count(
            DecisionOutcome.APPROVED
        ) == 1
        assert cottage.records(AuditKind.TOOL_CALL)[-1].replayed is True
        assert len(cottage.records(AuditKind.CHALLENGE)) == 2  # minted and consumed: no third


async def test_after_the_sixty_seconds_the_same_call_is_decided_afresh() -> None:
    async with open_cottage() as cottage:
        await _pause_after_a_yes(cottage)
        await cottage.clock.advance(61.0)

        late = await cottage.call(KITCHEN_NODE_KEY, "act", PAUSE, claims=NO_WAKE_WORD)

        assert late.outcome == ("needs_confirmation", "soft_confirmation_required")


async def test_the_same_key_with_other_arguments_is_a_conflict_and_nobody_is_asked() -> None:
    async with open_cottage() as cottage:
        await _pause_after_a_yes(cottage)
        other = act("media_play", key="pause-1", ids=[SPEAKER])

        mixed_up = await cottage.call(KITCHEN_NODE_KEY, "act", other, claims=NO_WAKE_WORD)

        assert mixed_up.state is None
        assert mixed_up.outcome == ("refused", "idempotency_conflict")
        assert cottage.state_of(SPEAKER) == "paused"


async def test_another_clients_identical_key_is_decided_on_its_own() -> None:
    async with open_cottage() as cottage:
        await _pause_after_a_yes(cottage)
        lamp_on = act("turn_on", key="pause-1", ids=[Elm.lounge_lamp])

        theirs = await cottage.call(LOUNGE_NODE_KEY, "act", lamp_on)

        assert theirs.outcome == ("ok", None)
        assert theirs.detail["replayed"] is False
        assert cottage.state_of(Elm.lounge_lamp) == "on"


async def test_a_suspended_client_is_refused_before_the_memory_is_looked_at() -> None:
    async with open_cottage() as cottage:
        await _pause_after_a_yes(cottage)
        suspended = client_entry(replace(kitchen_node(), suspended=True), KITCHEN_NODE_KEY)
        await cottage.edit_clients(edited_clients("kitchen-node", suspended))

        again = await cottage.call(KITCHEN_NODE_KEY, "act", PAUSE, claims=NO_WAKE_WORD)

        # Turned away at the door of the mount, so no use case and no memory ever saw it
        # (the order INSIDE the use case is `tests/usecases_actuation/test_answer_memory.py`).
        assert (again.http_status, again.result) == (403, {})


async def test_a_rate_limited_client_is_refused_before_the_memory_is_looked_at() -> None:
    async with open_cottage() as cottage:
        await _pause_after_a_yes(cottage)

        answers = [
            await cottage.call(KITCHEN_NODE_KEY, "act", PAUSE, claims=NO_WAKE_WORD)
            for _ in range(ACTS_IN_A_MINUTE + 5)
        ]

        outcomes = [answer.outcome for answer in answers]
        assert outcomes[0] == ("ok", None), "a replay is an admitted call, and pays like one"
        assert outcomes[-1] == ("refused", "rate_limited")
        assert set(outcomes) == {("ok", None), ("refused", "rate_limited")}


async def test_a_dry_run_is_never_stored_and_never_answered_from_memory() -> None:
    light_on = act("turn_on", key="lamp-1", ids=[LIGHT])
    async with open_cottage() as cottage:
        rehearsed = await cottage.call(KITCHEN_NODE_KEY, "act", light_on | {"dry_run": True})
        real = await cottage.call(KITCHEN_NODE_KEY, "act", light_on)
        rehearsed_again = await cottage.call(KITCHEN_NODE_KEY, "act", light_on | {"dry_run": True})

        assert rehearsed.detail["dry_run"] is True
        assert (real.outcome, real.detail["replayed"]) == (("ok", None), False), (
            "the rehearsal left nothing behind that the real call could be answered from"
        )
        assert rehearsed_again.detail["dry_run"] is True, "and it is never answered from memory"
        assert "replayed" not in rehearsed_again.detail
        assert "would_change" in rehearsed_again.detail
        assert len(cottage.link.service_calls) == 1

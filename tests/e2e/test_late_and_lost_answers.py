"""An action whose outcome is not known in time: the hub is slow, or the answer never arrives.

The house has ALREADY changed in every scenario here, and somebody is about to be told otherwise.
What is at stake each time: doing it a second time, taking the wrong thing back, or saying that
things were left as they are. The other half, a run that failed for certain, is pinned in
tests/usecases_actuation/test_flows_a_person_meets.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AuditKind,
    CallService,
    EntityId,
    EntityLimits,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
)
from haso_house.ports import HaRequestFailedError
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    elm_policy,
    make_entity,
)
from tests.e2e.harness import Answer, Cottage, act, open_cottage, turn

CEILING, COUNTER = Elm.kitchen_ceiling, Elm.kitchen_counter
SPEAKER = Elm.lounge_speaker
SLOW_S, TOO_LATE_S, CALL_LIMIT_S = 8.0, 12.0, 10.0
"""A slow hub that still answers in time, one that does not, and what one call may take."""

DID_NOT_RESPOND = "I tried, but it didn't respond."
FAILED = ("unavailable", "execution_failed")
USED_UP = ("refused", "challenge_unknown")
LIGHT_ON, GOODNIGHT = "kitchen light on", "goodnight"
NO_WAKE_WORD = turn(wake_word=False)


def _teach_a_sentence(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(CEILING,))
    house.script_sentence(LIGHT_ON, heard)


@pytest.fixture
async def cottage() -> AsyncGenerator[Cottage]:
    async with open_cottage(_teach_a_sentence) as opened:
        yield opened


def on(light: EntityId, key: str) -> dict[str, Any]:
    return act("turn_on", key, ids=[light])


def said(text: str, key: str = "turn-1") -> dict[str, Any]:
    return {"text": text, "idempotency_key": key}


def undo(key: str = "undo-1") -> dict[str, Any]:
    return {"idempotency_key": key}


async def ask(
    cottage: Cottage, tool: str, arguments: dict[str, Any], *, after_s: float = 0.0, **how: Any
) -> Answer:
    """One call of the kitchen node, answered once `after_s` virtual seconds have passed."""
    asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, tool, arguments, **how))
    return await cottage.finish(asked, after_s=after_s)


def called(cottage: Cottage) -> list[tuple[str, tuple[EntityId, ...]]]:
    return [(call.service.dotted, call.entity_ids) for call in cottage.link.service_calls]


# --------------------------------------------- a sentence that ran out of time is not done again


@pytest.mark.parametrize("sentence", [LIGHT_ON, GOODNIGHT], ids=["an action", "a routine"])
async def test_a_sentence_the_house_may_have_carried_out_is_final_and_says_so(
    cottage: Cottage, sentence: str
) -> None:
    # A node hands a sentence answered `unavailable` to its language model, as it should when the
    # house is down. Here that model asks again under a key of its own, and what it asks for is
    # done twice: a routine started again, or, for "next track", a second song skipped.
    cottage.link.answer_late(CallService, TOO_LATE_S)

    late = await ask(cottage, "handle_utterance", said(sentence), after_s=CALL_LIMIT_S)

    assert late.outcome == ("partial", "some_calls_failed"), "final: no model gets the words"
    assert late.envelope["say"] == DID_NOT_RESPOND
    assert late.detail.get("changed", []) == []
    assert len(called(cottage)) == 1


async def test_a_scene_named_by_voice_that_ran_out_of_time_is_final_too(cottage: Cottage) -> None:
    saving = {"name": "date night"}
    asked = await ask(cottage, "save_scene", saving)
    await ask(cottage, "save_scene", saving, state=asked.state, confirm=True)
    cottage.link.answer_late(CallService, TOO_LATE_S)

    late = await ask(cottage, "handle_utterance", said("date night"), after_s=CALL_LIMIT_S)

    assert late.outcome == ("partial", "some_calls_failed"), "final: no model gets the words"
    assert late.envelope["say"] == DID_NOT_RESPOND


async def test_a_connection_lost_under_a_sentence_leaves_it_open_whether_it_was_done(
    cottage: Cottage,
) -> None:
    # The command had left when the link went. Home Assistant may well have carried it out.
    cottage.link.hold(CallService)
    asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said(LIGHT_ON)))
    await cottage.clock.settle()

    cottage.link.disconnect()
    lost = await cottage.finish(asked)

    assert lost.outcome == ("partial", "some_calls_failed"), "final: no model gets the words"
    assert lost.envelope["say"] == DID_NOT_RESPOND


async def test_a_sentence_that_did_nothing_for_certain_still_goes_on_to_the_model(
    cottage: Cottage,
) -> None:
    cottage.link.fail_next(CallService, HaRequestFailedError("home_assistant_error"))

    failed = await ask(cottage, "handle_utterance", said(LIGHT_ON))

    assert failed.outcome == FAILED
    assert called(cottage) == []


async def test_a_tool_call_that_ran_out_of_time_is_answered_as_before(cottage: Cottage) -> None:
    # No model reads a tool's `unavailable` as "nobody handled this": it is told in words.
    cottage.link.answer_late(CallService, TOO_LATE_S)

    late = await ask(cottage, "act", on(CEILING, "t-1"), after_s=CALL_LIMIT_S)

    assert (late.outcome, late.envelope["say"]) == (FAILED, DID_NOT_RESPOND)


# ------------------------------------------------- undo and unmute after a call that came late


async def test_undo_after_an_action_that_ran_out_of_time_takes_back_that_action(
    cottage: Cottage,
) -> None:
    await ask(cottage, "act", on(CEILING, "t-1"))
    await cottage.clock.advance(120.0)
    cottage.link.answer_late(CallService, TOO_LATE_S)
    await ask(cottage, "act", on(COUNTER, "t-2"), after_s=CALL_LIMIT_S)
    assert cottage.state_of(COUNTER) == "on", "it came on, whatever the hub said"
    cottage.link.answer_late(CallService, 0.0)

    undone = await ask(cottage, "undo", undo())

    assert (undone.outcome, undone.detail["changed"]) == (("ok", None), [COUNTER])
    assert (cottage.state_of(CEILING), cottage.state_of(COUNTER)) == ("on", "off")


async def test_undo_after_a_lost_connection_takes_back_that_action_too(cottage: Cottage) -> None:
    await ask(cottage, "act", on(CEILING, "t-1"))
    await cottage.clock.advance(120.0)
    cottage.link.hold(CallService)
    asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", on(COUNTER, "t-2")))
    await cottage.clock.settle()
    cottage.link.disconnect()
    await cottage.finish(asked)
    cottage.house.set_state(COUNTER, "on")  # the command had arrived
    cottage.link.release(CallService)
    cottage.link.reconnect()
    await cottage.clock.advance(1.0)  # the mirror has loaded the house again

    undone = await ask(cottage, "undo", undo())

    assert (undone.outcome, undone.detail["changed"]) == (("ok", None), [COUNTER])
    assert cottage.state_of(CEILING) == "on"


async def test_a_mute_that_ran_out_of_time_can_be_lifted(cottage: Cottage) -> None:
    # The speaker cannot mute, so it was sent a volume of 0. Nobody but the server knows 25 %.
    cottage.link.answer_late(CallService, TOO_LATE_S)
    mute, unmute = (act(kind, kind, ids=[SPEAKER]) for kind in ("mute", "unmute"))
    muting = cottage.begin(cottage.call(LOUNGE_NODE_KEY, "act", mute))
    await cottage.finish(muting, after_s=CALL_LIMIT_S)
    cottage.link.answer_late(CallService, 0.0)

    lifted = await cottage.call(LOUNGE_NODE_KEY, "act", unmute)

    assert lifted.outcome == ("ok", None)
    state = cottage.house.state_of(SPEAKER)
    assert state is not None and state.attributes["volume_level"] == 0.25


async def _volume(cottage: Cottage, action: str, **how: Any) -> Answer:
    asked = cottage.begin(
        cottage.call(LOUNGE_NODE_KEY, "act", act(action, f"{action}-1", ids=[SPEAKER], **how))
    )
    return await cottage.finish(asked, after_s=CALL_LIMIT_S)


@pytest.mark.parametrize(
    ("action", "how"), [("unmute", {}), ("set_volume", {"value": 40})], ids=["unmute", "a volume"]
)
async def test_a_volume_that_never_arrived_does_not_cost_the_one_before_the_mute(
    cottage: Cottage, action: str, how: dict[str, Any]
) -> None:
    # Nobody knows whether it arrived, and it did not. The player is silent still, and what an
    # `unmute` sets back is known to this server alone.
    assert (await _volume(cottage, "mute")).outcome == ("ok", None)
    cottage.link.hold(CallService)
    assert (await _volume(cottage, action, **how)).outcome == FAILED
    cottage.link.release(CallService)

    lifted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "again", ids=[SPEAKER]))

    assert lifted.outcome == ("ok", None)
    state = cottage.house.state_of(SPEAKER)
    assert state is not None and state.attributes["volume_level"] == 0.25


async def test_an_unmute_whose_caller_hung_up_and_that_never_arrived_can_be_said_again(
    cottage: Cottage,
) -> None:
    await _volume(cottage, "mute")
    cottage.link.hold(CallService)
    unmute = act("unmute", "unmute-1", ids=[SPEAKER])
    waiting = cottage.begin(cottage.call(LOUNGE_NODE_KEY, "act", unmute))
    await cottage.clock.advance(3.0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await cottage.clock.advance(CALL_LIMIT_S)
    cottage.link.release(CallService)

    lifted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "again", ids=[SPEAKER]))

    assert lifted.outcome == ("ok", None)


# ------------------------------------------------------------- "undo that" while it still runs


async def test_undo_while_an_action_runs_never_takes_back_the_one_before_it(
    cottage: Cottage,
) -> None:
    await ask(cottage, "act", on(CEILING, "t-1"))
    cottage.link.answer_late(CallService, SLOW_S)
    slow = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", on(COUNTER, "t-2")))
    await cottage.clock.advance(3.0)

    too_soon = await ask(cottage, "undo", undo("undo-1"))
    await cottage.finish(slow, after_s=SLOW_S)
    cottage.link.answer_late(CallService, 0.0)
    again = await ask(cottage, "undo", undo("undo-2"))

    assert too_soon.outcome == ("refused", "nothing_to_undo")
    assert (again.outcome, again.detail["changed"]) == (("ok", None), [COUNTER])
    assert (cottage.state_of(CEILING), cottage.state_of(COUNTER)) == ("on", "off")


async def test_of_two_actions_that_overlap_the_one_asked_last_is_undone(cottage: Cottage) -> None:
    cottage.link.answer_late(CallService, SLOW_S)
    slow = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", on(CEILING, "t-1")))
    await cottage.clock.advance(3.0)
    cottage.link.answer_late(CallService, 0.0)
    await ask(cottage, "act", on(COUNTER, "t-2"))
    await cottage.finish(slow, after_s=SLOW_S)  # asked first, and the last to END

    undone = await ask(cottage, "undo", undo())

    assert undone.detail["changed"] == [COUNTER]
    assert (cottage.state_of(CEILING), cottage.state_of(COUNTER)) == ("on", "off")


async def test_an_action_that_failed_for_certain_gives_the_place_back(cottage: Cottage) -> None:
    await ask(cottage, "act", on(CEILING, "t-1"))
    cottage.link.fail_next(CallService, HaRequestFailedError("home_assistant_error"))
    failed = await ask(cottage, "act", on(COUNTER, "t-2"))

    undone = await ask(cottage, "undo", undo())

    assert failed.outcome == FAILED
    assert undone.detail["changed"] == [CEILING]


# --------------------------------------------------- the answer to a confirmed action was lost


async def _yes(cottage: Cottage, arguments: dict[str, Any], state: str | None) -> Answer:
    return await cottage.call(
        KITCHEN_NODE_KEY, "act", arguments, claims=NO_WAKE_WORD, state=state, confirm=True
    )


async def test_a_yes_sent_again_is_never_told_that_things_were_left_as_they_are(
    cottage: Cottage,
) -> None:
    light_on = on(CEILING, "t-1")
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", light_on, claims=NO_WAKE_WORD)
    cottage.link.answer_late(CallService, SLOW_S)
    first = cottage.begin(_yes(cottage, light_on, asked.state))
    await cottage.clock.advance(3.0)

    running = await _yes(cottage, light_on, asked.state)
    await cottage.finish(first, after_s=SLOW_S)  # and this answer never reaches the node
    over = await _yes(cottage, light_on, asked.state)

    # The confirmation is used up, and stays so: only the words tell what became of it.
    assert running.outcome == over.outcome == ("refused", "challenge_unknown")
    assert running.envelope["say"] == "I'm still working on that."
    assert over.envelope["say"] == "I've already done that."
    assert called(cottage) == [("light.turn_on", (CEILING,))]


async def test_a_yes_sent_again_while_the_sentence_is_looked_up_again_is_told_the_truth(
    cottage: Cottage,
) -> None:
    # After the yes the sentence is recognised once more, on the house as it is then. That takes
    # time, nothing has been sent yet, and the light is about to come on.
    async def yes() -> Answer:
        how: dict[str, Any] = {"claims": NO_WAKE_WORD, "state": asked.state, "confirm": True}
        return await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said(LIGHT_ON), **how)

    asked = await ask(cottage, "handle_utterance", said(LIGHT_ON), claims=NO_WAKE_WORD)
    cottage.link.answer_late(RecogniseSentence, 1.5)
    first = cottage.begin(yes())
    await cottage.clock.advance(1.0)

    again = await yes()
    done = await cottage.finish(first, after_s=1.0)

    assert (again.outcome, again.envelope["say"]) == (USED_UP, "I'm still working on that.")
    assert done.outcome == ("ok", None)
    assert called(cottage) == [("light.turn_on", (CEILING,))]


async def test_a_key_used_for_something_else_meanwhile_hides_no_run(cottage: Cottage) -> None:
    light_on = on(CEILING, "t-1")
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", light_on, claims=NO_WAKE_WORD)
    cottage.link.answer_late(CallService, SLOW_S)
    first = cottage.begin(_yes(cottage, light_on, asked.state))
    await cottage.clock.advance(2.0)

    mixed_up = await cottage.call(KITCHEN_NODE_KEY, "act", on(COUNTER, "t-1"))
    again = await _yes(cottage, light_on, asked.state)
    over = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", light_on, claims=NO_WAKE_WORD))
    await cottage.clock.settle()

    assert mixed_up.outcome == ("refused", "idempotency_conflict")
    assert (again.outcome, again.envelope["say"]) == (USED_UP, "I'm still working on that.")
    assert not over.done(), "asked a second time about what is being done"
    assert (await cottage.finish(first, after_s=SLOW_S)).outcome == ("ok", None)
    assert (await cottage.finish(over)).detail["replayed"] is True
    assert called(cottage) == [("light.turn_on", (CEILING,))]


async def test_a_yes_to_a_call_that_never_ran_is_told_so(cottage: Cottage) -> None:
    light_on = on(CEILING, "t-1")
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", light_on, claims=NO_WAKE_WORD)
    newer = on(COUNTER, "t-2")
    await cottage.call(KITCHEN_NODE_KEY, "act", newer, claims=NO_WAKE_WORD)  # replaces it

    late = await _yes(cottage, light_on, asked.state)

    assert late.outcome == ("refused", "challenge_unknown")
    assert late.envelope["say"] == "That wasn't confirmed, so I've left things as they are."
    assert called(cottage) == []

async def test_a_yes_to_a_save_sent_again_is_told_that_it_was_saved(cottage: Cottage) -> None:
    async def yes() -> Answer:
        how: dict[str, Any] = {"state": asked.state, "confirm": True}
        return await cottage.call(KITCHEN_NODE_KEY, "save_scene", saving, **how)

    saving = {"name": "date night"}
    asked = await ask(cottage, "save_scene", saving)
    first = await yes()  # and this answer never reaches the node

    again = await yes()
    await cottage.clock.advance(61.0)
    much_later = await yes()

    assert (first.outcome, first.envelope["say"]) == (("ok", None), "Saved.")
    assert (again.outcome, again.envelope["say"]) == (USED_UP, "Saved.")
    assert much_later.envelope["say"] != "Saved."
    assert len(cottage.scene_store.scenes) == 1



async def test_two_polls_for_one_press_end_in_the_truth(cottage: Cottage) -> None:
    # The node's first poll lost its connection, so it asked again while the server held it.
    open_it = act("open", "b-1", ids=[Elm.lounge_blind])
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", open_it)
    polls = [
        cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", open_it, state=asked.state))
        for _ in range(2)
    ]
    await cottage.press(Elm.kitchen_button)
    lost, seen = [await cottage.finish(poll) for poll in polls]

    after = await cottage.call(KITCHEN_NODE_KEY, "act", open_it, state=seen.state or asked.state)

    assert lost.outcome == ("ok", None)
    assert after.envelope["say"] == "I've already done that."
    assert called(cottage) == [("cover.open_cover", (Elm.lounge_blind,))]


# --------------------------------------------------------- the caller hung up while it ran


async def _hang_up(cottage: Cottage, light_on: dict[str, Any], *, after_s: float) -> None:
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", light_on, claims=NO_WAKE_WORD)
    cottage.link.answer_late(CallService, SLOW_S)
    waiting = cottage.begin(_yes(cottage, light_on, asked.state))
    await cottage.clock.advance(after_s)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


async def test_a_call_started_over_waits_for_its_own_run_and_nobody_is_asked_again(
    cottage: Cottage,
) -> None:
    light_on = on(CEILING, "t-1")
    await _hang_up(cottage, light_on, after_s=3.0)

    again = cottage.begin(
        cottage.call(KITCHEN_NODE_KEY, "act", light_on, claims=NO_WAKE_WORD)  # no requestState
    )
    await cottage.clock.settle()
    assert not again.done(), "its run is still going"
    answer = await cottage.finish(again, after_s=SLOW_S)

    assert answer.outcome == ("ok", None), "asked a second time about what was confirmed"
    assert (answer.detail["changed"], answer.detail["replayed"]) == ([CEILING], True)
    assert len(called(cottage)) == 1
    assert len(cottage.records(AuditKind.EXECUTION)) == 1


MANY = tuple(EntityId(f"light.shelf_{n}") for n in range(32))


async def test_a_run_of_more_than_a_minute_is_not_done_twice_nor_denied() -> None:
    # Thirty-two lights, four at a time, on a hub that takes eight seconds for each: 64 seconds,
    # longer than an answer is kept from the moment its run began.
    def fill_the_shelves(house: FakeHouse) -> None:
        for light in MANY:
            house.add_entity(make_entity(light, area="kitchen"), "off")

    policy = replace(elm_policy(), limits=EntityLimits(32, 64))
    async with open_cottage(fill_the_shelves, policy=policy) as cottage:
        everything = act("turn_on", "t-1", ids=MANY)
        asked = await cottage.call(KITCHEN_NODE_KEY, "act", everything, claims=NO_WAKE_WORD)
        cottage.link.answer_late(CallService, SLOW_S)
        first = cottage.begin(_yes(cottage, everything, asked.state))
        await cottage.clock.advance(45.0)
        over = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", everything))
        for _ in range(4):
            await cottage.clock.advance(5.0)

        done, again = await cottage.finish(first), await cottage.finish(over)
        late_yes = await _yes(cottage, everything, asked.state)

        assert done.outcome == again.outcome == ("ok", None)
        assert again.detail == done.detail | {"replayed": True}
        assert late_yes.envelope["say"] == "I've already done that."
        assert len(called(cottage)) == len(MANY), "every light was switched twice"
        assert len(cottage.records(AuditKind.EXECUTION)) == 1


async def test_a_run_whose_caller_hung_up_can_be_undone_once_it_ended(cottage: Cottage) -> None:
    await _hang_up(cottage, on(CEILING, "t-1"), after_s=3.0)

    too_soon = await ask(cottage, "undo", undo("undo-1"))
    await cottage.clock.advance(SLOW_S)
    cottage.link.answer_late(CallService, 0.0)
    undone = await ask(cottage, "undo", undo("undo-2"))

    assert too_soon.outcome == ("refused", "nothing_to_undo")
    assert (undone.outcome, undone.detail["changed"]) == (("ok", None), [CEILING])

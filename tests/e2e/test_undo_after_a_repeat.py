""" "Undo that" after an action whose answer never came and that somebody then asked for again.

The house HAS changed, the person was told "it didn't respond", and says it once more. That
second run finds everything as asked. What "undo that" means is still what the first one changed.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import CallService, EntityId
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY, Elm
from tests.e2e.harness import Answer, Cottage, act

CEILING, COUNTER, SPEAKER = Elm.kitchen_ceiling, Elm.kitchen_counter, Elm.lounge_speaker
TOO_LATE_S, CALL_LIMIT_S = 12.0, 10.0
FAILED = ("unavailable", "execution_failed")
NOTHING = ("refused", "nothing_to_undo")


async def ask(
    cottage: Cottage, tool: str, arguments: dict[str, Any], *, late: bool = False
) -> Answer:
    """One call of the kitchen node; `late`: the house does it, and answers when it is too late."""
    cottage.link.answer_late(CallService, TOO_LATE_S if late else 0.0)
    asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, tool, arguments))
    return await cottage.finish(asked, after_s=CALL_LIMIT_S if late else 0.0)


def on(key: str, *lights: EntityId) -> dict[str, Any]:
    return act("turn_on", key, ids=list(lights))


async def undo(cottage: Cottage, key: str = "undo-1") -> Answer:
    return await ask(cottage, "undo", {"idempotency_key": key})


async def test_undo_takes_back_an_unanswered_action_after_it_was_asked_for_again(
    cottage: Cottage,
) -> None:
    lost = await ask(cottage, "act", on("turn-1", CEILING), late=True)
    repeated = await ask(cottage, "act", on("turn-2", CEILING))

    undone = await undo(cottage)

    assert (lost.outcome, repeated.outcome) == (FAILED, ("ok", None))
    assert (undone.outcome, undone.detail["changed"]) == (("ok", None), [CEILING])
    assert cottage.state_of(CEILING) == "off"
    # One level only, as ever.
    assert (await undo(cottage, "undo-2")).outcome == NOTHING


async def test_undo_does_so_after_a_second_answer_that_never_came_too(cottage: Cottage) -> None:
    await ask(cottage, "act", on("turn-1", CEILING), late=True)
    await ask(cottage, "act", on("turn-2", CEILING), late=True)
    await ask(cottage, "act", on("turn-3", CEILING))

    assert (await undo(cottage)).outcome == ("ok", None)
    assert cottage.state_of(CEILING) == "off"


@pytest.mark.parametrize("late", [False, True], ids=["an action", "a repeat"])
async def test_a_repeat_of_what_was_answered_still_leaves_nothing_to_undo(
    cottage: Cottage, *, late: bool
) -> None:
    # "Undo that" is about the last thing asked for, and that one changed nothing. The first one
    # was never answered here, and the second was: the third repeats an action that was answered.
    await ask(cottage, "act", on("turn-1", CEILING), late=late)
    await ask(cottage, "act", on("turn-2", CEILING))
    if late:
        await ask(cottage, "act", on("turn-3", CEILING))

    assert (await undo(cottage)).outcome == NOTHING
    assert cottage.state_of(CEILING) == "on"


async def test_an_unanswered_action_on_other_things_is_not_taken_back_by_a_later_undo(
    cottage: Cottage,
) -> None:
    # The counter light was on already. "Undo that" is about the counter, never the ceiling.
    cottage.house.set_state(COUNTER, "on")
    await cottage.clock.settle()
    await ask(cottage, "act", on("turn-1", CEILING), late=True)
    await ask(cottage, "act", on("turn-2", COUNTER))

    assert (await undo(cottage)).outcome == NOTHING
    assert cottage.state_of(CEILING) == "on"


async def test_undo_of_a_mute_that_was_said_twice_sets_back_the_volume_it_had(
    cottage: Cottage,
) -> None:
    # The speaker cannot mute: it was sent a volume of 0, and is at 0 when the mute is repeated.
    cottage.link.answer_late(CallService, TOO_LATE_S)
    mute = cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    await cottage.finish(cottage.begin(mute), after_s=CALL_LIMIT_S)
    cottage.link.answer_late(CallService, 0.0)
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-2", ids=[SPEAKER]))

    undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

    assert undone.outcome == ("ok", None)
    state = cottage.house.state_of(SPEAKER)
    assert state is not None and state.attributes["volume_level"] == 0.25

"""A player that cannot mute, muted by the server and then turned up by hand at the player itself.

Elm Cottage's lounge speaker is such a player (tests/e2e/test_mute_by_volume.py has the rest of
it), at 25 % when the cottage opens.
"""

from __future__ import annotations

from typing import Any

from haso_house.domain import JsonValue
from haso_house.testing import LAPTOP_KEY, LOUNGE_NODE_KEY, Elm
from tests.e2e.harness import OPERATOR, Cottage, act

SPEAKER = Elm.lounge_speaker


def volume(cottage: Cottage) -> JsonValue:
    state = cottage.house.state_of(SPEAKER)
    assert state is not None
    return state.attributes.get("volume_level")


async def by_hand(cottage: Cottage, volume_level: float) -> None:
    """Somebody turns the speaker itself."""
    cottage.house.set_state(SPEAKER, "playing", volume_level=volume_level)
    await cottage.clock.settle()


async def test_an_unmute_leaves_the_volume_that_somebody_set_by_hand_after_the_mute(
    cottage: Cottage,
) -> None:
    # Muted at 25 %. Hours later somebody turns the speaker to 10 %, a child asleep. An "unmute"
    # is no wish for what it was at before that.
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    await by_hand(cottage, 0.1)
    unmute: dict[str, Any] = {"action": "unmute", "targets": {"entity_ids": [SPEAKER]}}
    question = {"client": "lounge-node", "action": unmute}

    explained = await cottage.call(LAPTOP_KEY, "policy_explain", question, mount=OPERATOR)
    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", ids=[SPEAKER]))

    assert (unmuted.outcome, unmuted.detail["changed"]) == (("ok", None), [SPEAKER])
    assert "say" not in unmuted.envelope
    assert volume(cottage) == 0.1
    assert (explained.detail["outcome"], explained.detail["reason"]) == ("approved", None)
    # And what it was at before the mute is forgotten: silenced by hand, nobody remembers it.
    await by_hand(cottage, 0.0)
    again = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-3", ids=[SPEAKER]))
    assert again.outcome == ("refused", "volume_unknown")


async def test_undo_of_a_mute_sets_back_its_volume_after_somebody_set_another_by_hand(
    cottage: Cottage,
) -> None:
    # "Undo that" is a wish for what it was at: it puts back what the mute changed.
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    await by_hand(cottage, 0.1)

    undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

    assert (undone.outcome, undone.envelope["say"]) == (("ok", None), "Undone.")
    assert volume(cottage) == 0.25

"""`mute` and `unmute` of a player that cannot mute, through the real server and the house.

Home Assistant's Apple TV integration, for one, never says VOLUME_MUTE: there, `volume_mute`
fails. Elm Cottage's lounge speaker is such a player, at 25 % when the cottage opens; the
lounge TV and the kitchen speaker can mute. Every scenario checks the HOUSE as well as the answer.
The lounge is in the kitchen node's witness scope: from there, the kitchen button confirms.
"""

from __future__ import annotations

from typing import Any

from haso_house.domain import AuditKind, EntityId, JsonValue, ReasonCode
from haso_house.ports import LogEvent, MutingOutcome
from haso_house.testing import KITCHEN_NODE_KEY, LAPTOP_KEY, LOUNGE_NODE_KEY, Elm
from tests.e2e.harness import OPERATOR, Answer, Cottage, act, open_cottage, restarted

SPEAKER = Elm.lounge_speaker
TV = EntityId("media_player.lounge_tv")
LOUNGE_PLAYERS = {"area": "lounge", "domain": "media_player"}
NO_VOLUME = "I don't know what volume it was at. Tell me a volume."
LEFT_OUT = "Done, but I don't know what volume one of them was at. Tell me a volume."
TV_UNMUTED = ("media_player.volume_mute", [TV], {"is_volume_muted": False})


def attribute(cottage: Cottage, entity_id: EntityId, name: str) -> JsonValue:
    state = cottage.house.state_of(entity_id)
    assert state is not None
    return state.attributes.get(name)


type Sent = list[tuple[str, list[str], dict[str, Any]]]


def sent(cottage: Cottage, since: int = 0) -> Sent:
    """The calls Home Assistant was sent, from the `since`-th: service, targets and data."""
    calls = cottage.link.service_calls[since:]
    return [(call.service.dotted, sorted(call.entity_ids), dict(call.data)) for call in calls]


def unordered(calls: Sent) -> Sent:
    """The calls in an order of their own: one request sends its calls in an order of its own."""
    return sorted(calls, key=repr)


def explain(action: str) -> dict[str, Any]:
    targets = {"entity_ids": [SPEAKER]}
    return {"client": "lounge-node", "action": {"action": action, "targets": targets}}


async def unmuted_from_the_kitchen(cottage: Cottage, **targets: Any) -> tuple[Answer, Answer]:
    """The kitchen node asks to unmute (the speaker, unless told), then asks again while its
    button is pressed: the lounge is in its witness scope.
    """
    unmute = act("unmute", "kitchen-1", **(targets or {"ids": [SPEAKER]}))
    first = await cottage.call(KITCHEN_NODE_KEY, "act", unmute)
    button = Elm.kitchen_button
    return first, await cottage.retry_while_pressing(KITCHEN_NODE_KEY, unmute, first.state, button)


async def test_a_mute_sets_the_volume_to_0_and_the_unmute_sets_back_the_volume_it_had(
    cottage: Cottage,
) -> None:
    muted = await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    at_0 = attribute(cottage, SPEAKER, "volume_level")
    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", ids=[SPEAKER]))

    assert (muted.outcome, unmuted.outcome) == (("ok", None), ("ok", None))
    assert (at_0, attribute(cottage, SPEAKER, "volume_level")) == (0.0, 0.25)
    assert sent(cottage) == [
        ("media_player.volume_set", [SPEAKER], {"volume_level": 0.0}),  # never `volume_mute`
        ("media_player.volume_set", [SPEAKER], {"volume_level": 0.25}),
    ]
    # Set back, and forgotten: a second unmute has nothing to set back.
    again = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-3", ids=[SPEAKER]))
    assert again.outcome == ("refused", "volume_unknown")
    assert again.envelope["say"] == NO_VOLUME
    assert len(cottage.link.service_calls) == 2


async def test_an_unmute_leaves_the_volume_that_somebody_set_by_hand_after_the_mute(
    cottage: Cottage,
) -> None:
    # Muted at 25 %. Hours later somebody turns the speaker itself to 10 %, a child asleep. An
    # "unmute" is no wish for what it was at before that.
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    cottage.house.set_state(SPEAKER, "playing", volume_level=0.1)
    await cottage.clock.settle()

    explained = await cottage.call(LAPTOP_KEY, "policy_explain", explain("unmute"), mount=OPERATOR)
    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", ids=[SPEAKER]))

    assert (unmuted.outcome, unmuted.detail["changed"]) == (("ok", None), [SPEAKER])
    assert "say" not in unmuted.envelope
    assert attribute(cottage, SPEAKER, "volume_level") == 0.1
    assert (explained.detail["outcome"], explained.detail["reason"]) == ("approved", None)
    # And what it was at before the mute is forgotten: silenced by hand, it is not remembered.
    cottage.house.set_state(SPEAKER, "playing", volume_level=0.0)
    await cottage.clock.settle()
    again = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-3", ids=[SPEAKER]))
    assert again.outcome == ("refused", "volume_unknown")


async def test_undo_of_a_mute_sets_back_its_volume_after_somebody_set_another_by_hand(
    cottage: Cottage,
) -> None:
    # "Undo that" is a wish for what it was at: it puts back what the mute changed.
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    cottage.house.set_state(SPEAKER, "playing", volume_level=0.1)
    await cottage.clock.settle()

    undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

    assert (undone.outcome, undone.envelope["say"]) == (("ok", None), "Undone.")
    assert attribute(cottage, SPEAKER, "volume_level") == 0.25


async def test_an_unmute_of_a_player_the_server_never_muted_asks_for_a_volume(
    cottage: Cottage,
) -> None:
    refused = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", ids=[SPEAKER]))

    assert refused.outcome == ("refused", "volume_unknown")
    assert refused.envelope["say"] == NO_VOLUME
    assert cottage.link.service_calls == ()
    assert len(cottage.records(AuditKind.DECISION, ReasonCode.VOLUME_UNKNOWN)) == 1
    # The person says a volume, and that works as it always did.
    volume = await cottage.call(
        LOUNGE_NODE_KEY, "act", act("set_volume", "turn-2", 30, ids=[SPEAKER])
    )
    assert volume.outcome == ("ok", None)
    assert attribute(cottage, SPEAKER, "volume_level") == 0.3


async def test_after_a_restart_a_room_unmute_unmutes_the_tv_and_names_the_speaker() -> None:
    # The lounge was muted, then the server restarted: the TV is still muted, the speaker still at
    # 0, and nobody remembers what it was at. "Unmute the lounge" must still bring the TV back.
    async with open_cottage() as before:
        before.house.set_state(TV, "on", is_volume_muted=False)
        await before.clock.settle()
        muted = await before.call(LOUNGE_NODE_KEY, "act", act("mute", **LOUNGE_PLAYERS))

    async with restarted(before) as cottage:
        ran = len(cottage.link.service_calls)
        unmuted = await cottage.call(
            LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", **LOUNGE_PLAYERS)
        )

        assert muted.outcome == unmuted.outcome == ("ok", None)
        assert unmuted.envelope["say"] == LEFT_OUT
        assert (unmuted.detail["changed"], unmuted.detail["volume_unknown"]) == ([TV], [SPEAKER])
        assert sent(cottage, ran) == [TV_UNMUTED]  # the speaker is sent nothing
        assert attribute(cottage, TV, "is_volume_muted") is False
        assert attribute(cottage, SPEAKER, "volume_level") == 0.0  # silent until a volume is said


async def test_a_player_that_told_no_volume_when_it_was_muted_is_left_out_of_the_unmute(
    cottage: Cottage,
) -> None:
    # A player in standby tells no volume: its mute keeps none, and says so in the log.
    cottage.house.set_state(TV, "on", is_volume_muted=False)
    cottage.house.set_state(SPEAKER, "standby", volume_level=None)
    await cottage.clock.settle()

    muted = await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", **LOUNGE_PLAYERS))
    ran = len(cottage.link.service_calls)
    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", **LOUNGE_PLAYERS))

    assert muted.outcome == unmuted.outcome == ("ok", None)
    assert (unmuted.envelope["say"], unmuted.detail["volume_unknown"]) == (LEFT_OUT, [SPEAKER])
    assert sent(cottage, ran) == [TV_UNMUTED]
    lines = cottage.telemetry.events_named(LogEvent.MUTING_REMEMBERED)
    assert [dict(line.fields) for line in lines] == [
        {"outcome": MutingOutcome.NO_VOLUME, "entity_count": 1}  # never an entity id
    ]


async def test_a_room_unmute_after_a_volume_was_set_still_unmutes_what_can_mute(
    cottage: Cottage,
) -> None:
    # "Volume 20 in the lounge" after the mute: the speaker plays at 20 %, and what it was at
    # before the mute is forgotten. The TV is still muted.
    cottage.house.set_state(TV, "on", is_volume_muted=False, volume_level=0.3)
    await cottage.clock.settle()
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", **LOUNGE_PLAYERS))
    volume = act("set_volume", "turn-2", 20, **LOUNGE_PLAYERS)
    assert (await cottage.call(LOUNGE_NODE_KEY, "act", volume)).outcome == ("ok", None)

    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-3", **LOUNGE_PLAYERS))

    assert (unmuted.outcome, unmuted.detail["volume_unknown"]) == (("ok", None), [SPEAKER])
    assert attribute(cottage, TV, "is_volume_muted") is False
    assert attribute(cottage, SPEAKER, "volume_level") == 0.2  # left as it was set


async def test_a_dry_run_names_the_player_an_unmute_would_leave_out(cottage: Cottage) -> None:
    cottage.house.set_state(TV, "on", is_volume_muted=True)
    await cottage.clock.settle()

    answer = await cottage.call(
        LOUNGE_NODE_KEY, "act", act("unmute", **LOUNGE_PLAYERS) | {"dry_run": True}
    )

    assert (answer.outcome, answer.envelope.get("say")) == (("ok", None), None)
    assert (answer.detail["would_change"], answer.detail["volume_unknown"]) == ([TV], [SPEAKER])
    assert cottage.link.service_calls == ()


async def test_a_room_with_both_kinds_of_player_is_muted_and_unmuted_by_one_request(
    cottage: Cottage,
) -> None:
    cottage.house.set_state(TV, "on", is_volume_muted=False)
    await cottage.clock.settle()

    muted = await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", **LOUNGE_PLAYERS))
    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", **LOUNGE_PLAYERS))

    assert (muted.outcome, unmuted.outcome) == (("ok", None), ("ok", None))
    assert muted.detail["changed"] == unmuted.detail["changed"] == sorted([SPEAKER, TV])
    mute, unmute = sent(cottage)[:2], sent(cottage, 2)
    assert unordered(mute) == unordered(
        [
            ("media_player.volume_mute", [TV], {"is_volume_muted": True}),
            ("media_player.volume_set", [SPEAKER], {"volume_level": 0.0}),
        ]
    )
    assert unordered(unmute) == unordered(
        [
            ("media_player.volume_mute", [TV], {"is_volume_muted": False}),
            ("media_player.volume_set", [SPEAKER], {"volume_level": 0.25}),
        ]
    )
    assert attribute(cottage, SPEAKER, "volume_level") == 0.25
    assert attribute(cottage, TV, "is_volume_muted") is False


async def test_the_volume_set_back_is_held_inside_the_owners_clamp(cottage: Cottage) -> None:
    # Somebody turned it up to 80 % at the speaker itself, where no clamp of this server applies.
    cottage.house.set_state(SPEAKER, "playing", volume_level=0.8)
    await cottage.clock.settle()

    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", ids=[SPEAKER]))
    unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", ids=[SPEAKER]))

    assert unmuted.outcome == ("ok", None)
    assert unmuted.detail["clamped"] == {
        "clamp_id": "elm.volume",
        "requested": 80.0,
        "applied": 40.0,
    }
    assert attribute(cottage, SPEAKER, "volume_level") == 0.4


async def test_a_player_that_can_mute_is_muted_as_it_always_was(cottage: Cottage) -> None:
    speaker = Elm.kitchen_speaker
    cottage.house.set_state(speaker, "playing", is_volume_muted=False, volume_level=0.3)
    await cottage.clock.settle()

    muted = await cottage.call(KITCHEN_NODE_KEY, "act", act("mute", "turn-1", ids=[speaker]))
    unmuted = await cottage.call(KITCHEN_NODE_KEY, "act", act("unmute", "turn-2", ids=[speaker]))

    assert (muted.outcome, unmuted.outcome) == (("ok", None), ("ok", None))
    assert sent(cottage) == [
        ("media_player.volume_mute", [speaker], {"is_volume_muted": True}),
        ("media_player.volume_mute", [speaker], {"is_volume_muted": False}),
    ]
    assert attribute(cottage, speaker, "volume_level") == 0.3


async def test_undo_of_a_mute_sets_back_the_volume_of_each_player_and_unmutes_the_rest(
    cottage: Cottage,
) -> None:
    cottage.house.set_state(TV, "on", is_volume_muted=False)
    await cottage.clock.settle()
    muted = await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "turn-1", **LOUNGE_PLAYERS))
    ran = len(cottage.link.service_calls)

    undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

    assert (muted.outcome, undone.outcome) == (("ok", None), ("ok", None))
    assert unordered(sent(cottage, ran)) == unordered(
        [
            ("media_player.volume_mute", [TV], {"is_volume_muted": False}),
            ("media_player.volume_set", [SPEAKER], {"volume_level": 0.25}),
        ]
    )
    assert attribute(cottage, SPEAKER, "volume_level") == 0.25
    assert attribute(cottage, TV, "is_volume_muted") is False


async def test_undo_of_a_mute_sets_back_its_volume_after_another_client_unmuted(
    cottage: Cottage,
) -> None:
    # As the undo of `set_volume` does: the volume read before the mute, not the server's memory
    # of the player, which the kitchen's unmute spent.
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "lounge-1", ids=[SPEAKER]))
    _, theirs = await unmuted_from_the_kitchen(cottage)
    ran = len(cottage.link.service_calls)

    undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

    assert theirs.outcome == ("ok", None)
    assert (undone.outcome, undone.envelope["say"]) == (("ok", None), "Undone.")
    assert sent(cottage, ran) == [("media_player.volume_set", [SPEAKER], {"volume_level": 0.25})]


async def test_an_unmute_confirmed_at_the_button_sets_back_the_volume_and_forgets_it(
    cottage: Cottage,
) -> None:
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "lounge-1", ids=[SPEAKER]))

    first, final = await unmuted_from_the_kitchen(cottage)
    again = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "lounge-2", ids=[SPEAKER]))

    assert first.outcome == ("needs_confirmation", "witness_required")
    assert final.outcome == ("ok", None)
    assert attribute(cottage, SPEAKER, "volume_level") == 0.25
    assert again.outcome == ("refused", "volume_unknown")  # set back, and forgotten


async def test_a_room_unmute_confirmed_at_the_button_runs_what_the_question_was_about(
    cottage: Cottage,
) -> None:
    # The speaker, whose volume nobody remembers, is sent nothing: the question is about the TV
    # alone, and the press approves exactly what then runs.
    cottage.house.set_state(TV, "on", is_volume_muted=True)
    await cottage.clock.settle()

    first, final = await unmuted_from_the_kitchen(cottage, **LOUNGE_PLAYERS)

    assert first.outcome == ("needs_confirmation", "witness_required")
    assert first.envelope["say"] == "Press the confirm button to unmute 1 thing in the Lounge."
    assert (final.outcome, final.envelope["say"]) == (("ok", None), LEFT_OUT)
    assert sent(cottage) == [TV_UNMUTED]
    assert attribute(cottage, SPEAKER, "volume_level") == 0.25  # left as it was


async def test_a_press_never_sets_back_a_volume_kept_after_the_question_was_asked(
    cottage: Cottage,
) -> None:
    # The press confirms the volume the question was bound to. While it waits, the lounge sets
    # 30 % and mutes again: an unmute would now set back 30, which nobody was asked about.
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "lounge-1", ids=[SPEAKER]))
    unmute = act("unmute", "kitchen-1", ids=[SPEAKER])
    first = await cottage.call(KITCHEN_NODE_KEY, "act", unmute)
    await cottage.call(LOUNGE_NODE_KEY, "act", act("set_volume", "lounge-2", 30, ids=[SPEAKER]))
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", "lounge-3", ids=[SPEAKER]))
    ran = len(cottage.link.service_calls)

    final = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, unmute, first.state, Elm.kitchen_button
    )

    assert final.outcome == ("refused", "policy_changed")
    assert cottage.link.service_calls[ran:] == ()
    assert attribute(cottage, SPEAKER, "volume_level") == 0.0


async def test_the_operator_is_told_what_an_unmute_would_do_now(cottage: Cottage) -> None:
    before = await cottage.call(LAPTOP_KEY, "policy_explain", explain("unmute"), mount=OPERATOR)
    await cottage.call(LOUNGE_NODE_KEY, "act", act("mute", ids=[SPEAKER]))
    after = await cottage.call(LAPTOP_KEY, "policy_explain", explain("unmute"), mount=OPERATOR)

    assert (before.detail["outcome"], before.detail["reason"]) == ("refused", "volume_unknown")
    assert [row["rule"] for row in before.detail["verdicts"]] == ["volume_unknown"]
    assert (after.detail["outcome"], after.detail["tier"]) == ("approved", "key_alone")
    assert after.detail["services"] == ["media_player.volume_set"]
    assert attribute(cottage, SPEAKER, "volume_level") == 0.0  # explained, and nothing ran


async def test_a_restart_forgets_every_volume_it_would_have_set_back() -> None:
    async with open_cottage() as before:
        muted = await before.call(LOUNGE_NODE_KEY, "act", act("mute", ids=[SPEAKER]))

    async with restarted(before) as cottage:  # the memory lived in the process that is gone
        unmuted = await cottage.call(LOUNGE_NODE_KEY, "act", act("unmute", "turn-2", ids=[SPEAKER]))

        assert muted.outcome == ("ok", None)
        assert unmuted.outcome == ("refused", "volume_unknown")
        assert attribute(cottage, SPEAKER, "volume_level") == 0.0  # still silent, as it was left

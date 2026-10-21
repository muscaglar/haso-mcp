"""A mood, through the real server: `set_light` gives lights a colour or a white in one call each.

Elm Cottage opens colours to a key (`colors: {key_alone: true}`) and keeps a white between 2200 and
6500 kelvin. Its lounge has a dimmer, a lamp that shows colours and whites, and a colour strip;
its kitchen a white that warms and cools, a plug shown as a light, and a colour pendant. Every
scenario reads the HOUSE as well as the answer: what counts is what the lights do.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from haso_house.domain import AuditKind, EntityId, PolicyDocument, Recognition, RecognitionSource
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    elm_policy,
)
from tests.e2e.harness import OPERATOR, Cottage, open_cottage, turn

LAMP, SHELF, DIMMER = (
    EntityId("light.lounge_lamp"),
    EntityId("light.lounge_shelf"),
    EntityId("light.lounge_ceiling"),
)
TABLE, COUNTER = EntityId("light.kitchen_table"), EntityId("light.kitchen_counter")
CEILING = Elm.kitchen_ceiling
NO_COLOURS: PolicyDocument = replace(elm_policy(), colors_key_alone=False)


def set_light(
    key: str = "turn-1", targets: dict[str, Any] | None = None, **light: Any
) -> dict[str, Any]:
    """The arguments of one `set_light`; no `targets` means the caller's own room."""
    return {
        "action": "set_light",
        "targets": targets or {"domain": "light"},
        "light": light,
        "idempotency_key": key,
    }


def attributes(cottage: Cottage, entity_id: EntityId) -> dict[str, Any]:
    state = cottage.house.state_of(entity_id)
    assert state is not None
    return dict(state.attributes)


async def test_a_mood_of_a_room_is_one_call_and_each_light_takes_what_it_can(
    cottage: Cottage,
) -> None:
    # "Set up something romantic in here": low, orange where a light shows colours, warm where it
    # can only warm its white, and the dimmer only dims.
    mood = set_light(brightness=25, color="darkorange", color_temp="warm")

    answer = await cottage.call(LOUNGE_NODE_KEY, "act", mood)

    assert answer.outcome == ("ok", None)
    assert sorted(answer.detail["changed"]) == [DIMMER, LAMP, SHELF]
    assert answer.detail["left_out"] == {DIMMER: ["color", "color_temp"]}
    assert answer.envelope["say"] == "Done, but 1 of those lights can't take all of that."
    for light in (LAMP, SHELF):
        assert attributes(cottage, light) | {"rgb_color": [255, 140, 0], "brightness": 64} == (
            attributes(cottage, light)
        )
    assert cottage.state_of(DIMMER) == "on"
    assert attributes(cottage, DIMMER)["brightness"] == 64
    assert "rgb_color" not in attributes(cottage, DIMMER)
    execution = cottage.records(AuditKind.EXECUTION)[-1]
    assert execution.services == ("light.turn_on",)


async def test_a_white_is_warmed_only_as_far_as_the_owner_allows_and_the_answer_says_so(
    cottage: Cottage,
) -> None:
    answer = await cottage.call(
        KITCHEN_NODE_KEY, "act", set_light(targets={"entity_ids": [CEILING]}, color_temp=1800)
    )

    assert answer.outcome == ("ok", None)
    assert answer.detail["clamped"] == {
        "clamp_id": "elm.white",
        "requested": 1800.0,
        "applied": 2200.0,
    }
    assert attributes(cottage, CEILING)["color_temp_kelvin"] == 2200
    assert "say" not in answer.envelope  # a clamp is a complete success, as for any number


async def test_a_colour_a_white_light_cannot_show_is_said_and_the_light_is_left_white(
    cottage: Cottage,
) -> None:
    answer = await cottage.call(
        KITCHEN_NODE_KEY, "act", set_light(targets={"entity_ids": [CEILING]}, color="red")
    )

    assert answer.outcome == ("ok", None)
    assert answer.envelope["say"] == "Done, but that light can't take the colour."
    assert answer.detail["left_out"] == {CEILING: ["color"]}
    assert cottage.state_of(CEILING) == "on"
    assert "rgb_color" not in attributes(cottage, CEILING)


async def test_without_the_owners_word_a_colour_waits_for_the_button() -> None:
    async with open_cottage(policy=NO_COLOURS) as cottage:
        red = set_light(targets={"entity_ids": [TABLE]}, color="red")

        asked = await cottage.call(KITCHEN_NODE_KEY, "act", red)
        assert asked.outcome == ("needs_confirmation", "witness_required")
        assert "rgb_color" not in attributes(cottage, TABLE)

        done = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, red, asked.state, Elm.kitchen_button
        )

        assert done.outcome == ("ok", None)
        assert attributes(cottage, TABLE)["rgb_color"] == [255, 0, 0]
        # The lounge node has no button: it is told so, and its lamp keeps its light.
        lamp = await cottage.call(
            LOUNGE_NODE_KEY, "act", set_light(targets={"entity_ids": [LAMP]}, color="red")
        )
        assert lamp.outcome == ("refused", "witness_unavailable")
        assert "rgb_color" not in attributes(cottage, LAMP)
        # A white is a number, not a colour: it runs on the key alone inside its clamp.
        white = await cottage.call(
            LOUNGE_NODE_KEY, "act", set_light("turn-2", {"entity_ids": [LAMP]}, color_temp=3000)
        )
        assert white.outcome == ("ok", None)


async def test_a_look_meets_never_scope_and_taint_as_any_action_does(cottage: Cottage) -> None:
    release = set_light(targets={"entity_ids": [Elm.door_release]}, color="green")
    elsewhere = set_light("turn-2", {"entity_ids": ["light.study_desk"]}, color="green")
    tainted = turn(tainted=True, sources=["web"])

    never = await cottage.call(KITCHEN_NODE_KEY, "act", release)
    absent = await cottage.call(KITCHEN_NODE_KEY, "act", elsewhere)
    taint = await cottage.call(
        KITCHEN_NODE_KEY, "act", set_light("turn-3", color="green"), claims=tainted
    )

    assert never.outcome == ("refused", "never_tier")
    assert absent.outcome == ("miss", "no_match")
    assert taint.outcome == ("refused", "tainted_session")
    assert cottage.link.service_calls == ()


async def test_a_dry_run_of_a_look_shows_what_would_be_left_out_and_changes_nothing(
    cottage: Cottage,
) -> None:
    dry = {**set_light(color="teal"), "dry_run": True}

    answer = await cottage.call(KITCHEN_NODE_KEY, "act", dry)

    assert answer.outcome == ("ok", None)
    assert answer.detail["left_out"] == {CEILING: ["color"], COUNTER: ["color"]}
    assert sorted(answer.detail["would_change"]) == [CEILING, COUNTER, TABLE]
    assert "say" not in answer.envelope
    assert cottage.link.service_calls == ()


async def test_undo_gives_a_light_back_the_colour_it_had(cottage: Cottage) -> None:
    table = {"entity_ids": [TABLE]}
    await cottage.call(
        KITCHEN_NODE_KEY, "act", set_light("turn-1", table, color="blue", brightness=50)
    )
    await cottage.call(KITCHEN_NODE_KEY, "act", set_light("turn-2", table, color="red"))
    assert attributes(cottage, TABLE)["rgb_color"] == [255, 0, 0]

    undone = await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

    assert undone.outcome == ("ok", None)
    assert attributes(cottage, TABLE)["rgb_color"] == [0, 0, 255]
    assert attributes(cottage, TABLE)["brightness"] == 128


async def test_a_colour_that_is_no_colour_is_refused_and_never_repeated(cottage: Cottage) -> None:
    answer = await cottage.call(KITCHEN_NODE_KEY, "act", set_light(color="zzMARKERzz"))

    assert answer.outcome == ("refused", "invalid_arguments")
    assert b"zzMARKERzz" not in answer.body
    assert cottage.link.service_calls == ()


async def test_the_owner_sees_a_look_explained_light_by_light(cottage: Cottage) -> None:
    red = {key: value for key, value in set_light(color="red").items() if key != "idempotency_key"}

    answer = await cottage.call(
        LAPTOP_KEY, "policy_explain", {"client": "kitchen-node", "action": red}, mount=OPERATOR
    )

    assert answer.outcome == ("ok", None)
    assert answer.detail["left_out"] == {CEILING: ["color"], COUNTER: ["color"]}
    assert answer.detail["services"] == ["light.turn_on"]
    assert cottage.link.service_calls == ()


# ------------------------------------------------------------------------------------------------
# The fast path: Home Assistant's own light sentence with a colour or a white plans `set_light`.
# ------------------------------------------------------------------------------------------------


def _teach_the_red_kitchen(house: FakeHouse) -> None:
    house.script_sentence(
        "make the kitchen ceiling red",
        Recognition(RecognitionSource.BUILTIN, "HassLightSet", {"color": "red"}, (CEILING,)),
    )
    house.script_sentence(
        "make the kitchen table red",
        Recognition(RecognitionSource.BUILTIN, "HassLightSet", {"color": "red"}, (TABLE,)),
    )


def _sentence(text: str, key: str = "turn-1") -> dict[str, Any]:
    return {"text": text, "idempotency_key": key}


async def test_a_sentence_that_gives_a_white_light_a_colour_says_what_it_could_not_do() -> None:
    async with open_cottage(_teach_the_red_kitchen) as cottage:
        answer = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", _sentence("make the kitchen ceiling red")
        )

        assert answer.outcome == ("ok", None)
        assert answer.envelope["say"] == "Done, but that light can't take the colour."
        assert answer.detail["intent"] == "HassLightSet"
        assert answer.detail["left_out"] == {CEILING: ["color"]}
        assert cottage.state_of(CEILING) == "on"


async def test_a_spoken_colour_meets_the_owners_word_as_a_called_one_does() -> None:
    async with open_cottage(_teach_the_red_kitchen, policy=NO_COLOURS) as cottage:
        said = _sentence("make the kitchen table red")

        asked = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said)
        assert asked.outcome == ("needs_confirmation", "witness_required")

        done = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, said, asked.state, Elm.kitchen_button, tool="handle_utterance"
        )

        assert done.outcome == ("ok", None)
        assert attributes(cottage, TABLE)["rgb_color"] == [255, 0, 0]

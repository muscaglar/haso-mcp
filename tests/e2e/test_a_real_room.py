"""A room as a real house has it, and a hub as slow as a real one, through the real server.

At home no device is one entity. Elm Cottage's kitchen counter light is a plug shown as a light:
a `switch` twin shares its name, and the room also holds the plug's sensors, its firmware `update`
and its restart `button`. A DESCRIBED request means what the action can act on; what a caller
writes out is judged exactly as written.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import CallService, EntityId
from haso_house.testing import KITCHEN_NODE_KEY, LAPTOP_KEY, Elm
from tests.e2e.harness import OPERATOR, Cottage, act

KITCHEN_LIGHTS = [Elm.kitchen_ceiling, Elm.kitchen_counter, EntityId("light.kitchen_table")]
COOKING = EntityId("scene.kitchen_cooking")
BESIDE_THE_LIGHTS = (Elm.kitchen_counter_plug, Elm.kitchen_counter_firmware, COOKING)
SLOW_HUB_S = 6.0
"""How late a cloud hub answers a call it carried out at once: over the old bound, under the new."""


async def test_a_lamp_behind_a_plug_is_switched_by_its_name_and_its_twin_is_left_alone(
    cottage: Cottage,
) -> None:
    switched = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", name="Kitchen Counter"))

    assert switched.outcome == ("ok", None)
    assert switched.detail["changed"] == [Elm.kitchen_counter]
    assert cottage.state_of(Elm.kitchen_counter) == "on"
    assert cottage.state_of(Elm.kitchen_counter_plug) == "off"


async def test_the_kitchen_means_its_lights_with_no_wider_tier_and_nothing_else_touched(
    cottage: Cottage,
) -> None:
    before = [cottage.state_of(entity_id) for entity_id in BESIDE_THE_LIGHTS]

    for number, (action, state) in enumerate([("turn_on", "on"), ("turn_off", "off")]):
        room = await cottage.call(
            KITCHEN_NODE_KEY, "act", act(action, key=f"room-{number}", area="kitchen")
        )

        # Twelve entities stand in the kitchen: counted as they are, this would ask for a witness.
        assert room.outcome == ("ok", None), action
        assert room.detail["changed"] == sorted(KITCHEN_LIGHTS)
        assert [cottage.state_of(light) for light in KITCHEN_LIGHTS] == [state] * 3
    assert [cottage.state_of(entity_id) for entity_id in BESIDE_THE_LIGHTS] == before
    assert {call.service.dotted for call in cottage.link.service_calls} == {
        "light.turn_on",
        "light.turn_off",
    }


async def test_the_operator_is_told_what_the_room_means_exactly_as_act_decides_it(
    cottage: Cottage,
) -> None:
    room_off = {"action": "turn_off", "targets": {"area": "kitchen"}}

    explained = await cottage.call(
        LAPTOP_KEY, "policy_explain", {"client": "kitchen-node", "action": room_off}, mount=OPERATOR
    )

    assert explained.outcome == ("ok", None)
    assert explained.detail["tier"] == "key_alone"
    assert [row["entity_id"] for row in explained.detail["verdicts"]] == sorted(KITCHEN_LIGHTS)


async def test_a_scene_is_run_by_its_name_although_its_state_is_unknown(cottage: Cottage) -> None:
    assert cottage.state_of(COOKING) == "unknown"  # a scene that never ran is not a dead device

    cooking = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", name="Kitchen Cooking"))

    assert cooking.outcome == ("ok", None)
    assert cooking.detail["changed"] == [COOKING]


@pytest.mark.parametrize(
    ("arguments", "refusal"),
    [
        (act("turn_on", ids=[Elm.kitchen_counter_plug]), "unsupported_action"),
        (act("turn_on", ids=[Elm.kitchen_counter_firmware]), "never_tier"),
        (act("turn_on", name="Kitchen Counter", domain="switch"), "unsupported_action"),
        (act("open", name="Kitchen Counter"), "unsupported_action"),
    ],
    ids=[
        "the twin by id",
        "the firmware by id",
        "the twin by domain",
        "nothing of that name opens",
    ],
)
async def test_what_is_written_out_is_refused_exactly_as_before(
    cottage: Cottage, arguments: dict[str, Any], refusal: str
) -> None:
    answer = await cottage.call(KITCHEN_NODE_KEY, "act", arguments)

    assert answer.outcome == ("refused", refusal)
    assert cottage.link.service_calls == ()


async def test_a_slow_hubs_late_answer_is_a_success_that_replays_and_can_be_undone(
    cottage: Cottage,
) -> None:
    cottage.link.answer_late(CallService, SLOW_HUB_S)
    light_on = act("turn_on", ids=[Elm.kitchen_ceiling])

    asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", light_on))
    switched = await cottage.finish(asked, after_s=SLOW_HUB_S)

    assert switched.outcome == ("ok", None)
    assert switched.detail["changed"] == [Elm.kitchen_ceiling]

    again = await cottage.call(KITCHEN_NODE_KEY, "act", light_on)  # the node retries its own turn

    assert (again.outcome, again.detail["replayed"]) == (("ok", None), True)
    assert len(cottage.link.service_calls) == 1

    asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"}))
    undone = await cottage.finish(asked, after_s=SLOW_HUB_S)

    assert undone.outcome == ("ok", None), "what a late answer confirmed was remembered"
    assert cottage.state_of(Elm.kitchen_ceiling) == "off"

"""What the house has and nobody could read: no name finds it, and no scene moves it unsaid.

Home Assistant's registry can hold a row without an identity, or with a device that is gone. That
thing is left out, because its labels could not be known. A scene that sets it was reviewed for
lights, and this one may be a light that nobody is allowed to touch.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from haso_house.domain import EntityId
from haso_house.testing import KITCHEN_NODE_KEY, Elm, FakeHouse, make_entity
from tests.e2e.harness import act, open_cottage

COOKING = EntityId("scene.kitchen_cooking")
OUTLETS = make_entity("switch.kitchen_outlets", platform="group")
KETTLE = make_entity("switch.kettle_plug", platform="tplink")
STRIP = make_entity("light.kitchen_strip", area="kitchen", platform="switch_as_x")
PAIR = make_entity("light.kitchen_pair", area="kitchen", platform="group")


def a_light_of_the_scene(house: FakeHouse) -> None:
    house.garble(Elm.kitchen_counter)


def a_light_in_a_group_of_the_scene(house: FakeHouse) -> None:
    house.add_entity(PAIR, "off", entity_id=[Elm.kitchen_ceiling, Elm.kitchen_counter])
    house.set_state(COOKING, "unknown", entity_id=[PAIR.entity_id])
    house.garble(Elm.kitchen_counter)


def a_plug_behind_a_light_of_the_scene(house: FakeHouse) -> None:
    house.add_entity(KETTLE, "on")
    house.add_entity(OUTLETS, "on", entity_id=[KETTLE.entity_id])
    house.add_entity(replace(STRIP, shows=OUTLETS), "on")
    house.set_state(COOKING, "unknown", entity_id=[STRIP.entity_id])
    house.garble(KETTLE.entity_id)


@pytest.mark.parametrize(
    "garbled",
    [a_light_of_the_scene, a_light_in_a_group_of_the_scene, a_plug_behind_a_light_of_the_scene],
)
async def test_a_scene_does_not_run_while_something_it_moves_cannot_be_read(
    garbled: Callable[[FakeHouse], None],
) -> None:
    async with open_cottage(garbled) as cottage:
        cottage.house.set_state(Elm.lounge_lamp, "on")  # a picture that is brought up to date
        ran = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[COOKING]))

        assert ran.outcome == ("miss", "no_match")
        assert cottage.house.service_calls == []


async def test_it_answers_like_a_thing_that_is_not_there_and_the_rest_of_the_room_works() -> None:
    async with open_cottage(a_light_of_the_scene) as cottage:
        left_out = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_counter])
        )
        absent = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", "turn-2", ids=["light.kitchen_nowhere"])
        )
        ceiling = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", "turn-3", ids=[Elm.kitchen_ceiling])
        )

        assert left_out.body == absent.body
        assert ceiling.outcome == ("ok", None)

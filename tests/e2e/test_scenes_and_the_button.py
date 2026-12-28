"""An audited scene that sets a light labelled `haso_witness`, as each of two rooms meets it.

The light's owner said that nothing moves it without a press of the button. The scene was looked
over as "a scene of lights", and stands for no less than the lights it sets.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import WITNESS_LABEL, EntityId
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    make_entity,
)
from tests.e2e.harness import act, open_cottage

COOKING, MOVIE = EntityId("scene.kitchen_cooking"), EntityId("scene.lounge_movie")


def label_the_lights(house: FakeHouse) -> None:
    """The lamp of the lounge's scene, and the counter light of the kitchen's."""
    for entity in house.registries().entities:
        if entity.entity_id in (Elm.lounge_lamp, Elm.kitchen_counter):
            house.update_entity(replace(entity, labels=frozenset({WITNESS_LABEL})))


async def test_a_room_with_no_button_cannot_move_a_labelled_light_by_way_of_a_scene() -> None:
    async with open_cottage(label_the_lights) as cottage:
        light = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_on", ids=[Elm.lounge_lamp]))
        scene = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_on", "turn-2", ids=[MOVIE]))

        assert light.outcome == ("refused", "witness_unavailable")
        assert scene.outcome == light.outcome
        assert cottage.state_of(Elm.lounge_lamp) == "off"


async def test_a_room_with_a_button_is_asked_for_the_press_before_such_a_scene_runs() -> None:
    async with open_cottage(label_the_lights) as cottage:
        arguments = act("turn_on", ids=[COOKING])
        asked = await cottage.call(KITCHEN_NODE_KEY, "act", arguments)
        ran = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, arguments, asked.state, Elm.kitchen_button
        )

        assert asked.outcome == ("needs_confirmation", "witness_required")
        assert (ran.outcome, ran.detail["changed"]) == (("ok", None), [COOKING])


@pytest.mark.parametrize("key", [KITCHEN_NODE_KEY, LOUNGE_NODE_KEY])
async def test_a_scene_out_of_reach_tells_nothing_of_what_it_sets(key: str) -> None:
    def study_scene(house: FakeHouse) -> None:
        label_the_lights(house)
        scene = make_entity("scene.study_reading", area="study", platform="homeassistant")
        house.add_entity(scene, "unknown", entity_id=[Elm.lounge_lamp])

    async with open_cottage(study_scene) as cottage:
        there = await cottage.call(key, "act", act("turn_on", ids=["scene.study_reading"]))
        not_there = await cottage.call(key, "act", act("turn_on", ids=["scene.study_writing"]))

        assert there.body == not_there.body
        assert there.outcome == ("miss", "no_match")

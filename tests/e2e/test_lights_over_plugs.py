"""A light that switches a labelled plug, seen from a room: what is kept in a scene, and what runs.

The kitchen gets a light that SHOWS a group of plugs ("Show as light"), as a strip of outlets is.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import CRITICAL_LABEL, EntityId
from haso_house.testing import KITCHEN_NODE_KEY, Elm, FakeHouse, make_entity
from tests.e2e.harness import act, open_cottage
from tests.e2e.test_agent_scenes import KITCHEN_LIGHTS, said, save

STRIP = EntityId("light.kitchen_strip")
FREEZER = make_entity("switch.freezer_plug", platform="tplink", labels=(CRITICAL_LABEL,))
KETTLE = make_entity("switch.kettle_plug", platform="tplink")


def outlets(house: FakeHouse) -> None:
    """The freezer's plug and the kettle's, switched together by one light of the kitchen."""
    group = make_entity("switch.kitchen_outlets", platform="group")
    strip = replace(make_entity(STRIP, area="kitchen", platform="switch_as_x"), shows=group)
    for plug in (FREEZER, KETTLE):
        house.add_entity(plug, "on")
    house.add_entity(group, "on", entity_id=[FREEZER.entity_id, KETTLE.entity_id])
    house.add_entity(strip, "on", color_mode="onoff", supported_color_modes=["onoff"])


async def test_a_scene_kept_of_a_room_can_be_run_whatever_stands_behind_one_of_its_lights() -> None:
    async with open_cottage(outlets) as cottage:
        _, done = await save(cottage, "Cooking Late", key=KITCHEN_NODE_KEY)
        assert (done.outcome, done.detail["lights"]) == (("ok", None), len(KITCHEN_LIGHTS))

        ran = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said("cooking late"))

        assert (ran.outcome, ran.detail["changed"]) == (("ok", None), sorted(KITCHEN_LIGHTS))
        assert cottage.state_of(FREEZER.entity_id) == "on"


@pytest.mark.parametrize("kind", ["state", "last_changed"])
async def test_a_light_that_no_request_can_move_reads_as_one_that_is_not_there(kind: str) -> None:
    async with open_cottage(outlets) as cottage:
        found = await cottage.call(KITCHEN_NODE_KEY, "find", {"query": "strip"})
        asked = {"kind": kind, "entity_ids": [STRIP]}
        read = await cottage.call(KITCHEN_NODE_KEY, "query", asked)
        moved = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_off", ids=[STRIP]))

        assert found.detail["entities"] == []
        assert read.outcome == ("miss", "no_match")
        assert moved.outcome == ("refused", "never_tier")
        assert cottage.state_of(Elm.kitchen_counter) == "off"

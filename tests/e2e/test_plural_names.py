"""A name said in the plural, "turn off the lounge lamps", through the real server.

The resolver finds "Lounge Lamp" for it when nothing is named exactly so. Finding is ALL it does:
the answer to the plural is the answer to the singular, refusals, confirmations and caps included.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import EntityId
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY, FakeHouse, make_entity
from tests.e2e.harness import Cottage, act, open_cottage

KITCHEN_TABLE = EntityId("light.kitchen_table")
FAIRY = [EntityId(f"light.kitchen_fairy_{number}") for number in range(1, 14)]


def _fairy_lights(count: int) -> Any:
    def furnish(house: FakeHouse) -> None:
        for light in FAIRY[:count]:
            house.add_entity(make_entity(light, area="kitchen", name="Fairy Light"), "off")

    return furnish


ANSWERED = {
    ("turn_on", "Kitchen Ceiling"): ("ok", None),
    ("turn_on", "Lounge Lamp"): ("ok", None),  # a dry run: `detail` says a witness would be needed
    ("open", "Lounge Blind"): ("refused", "witness_unavailable"),
    ("turn_on", "Front Door Release"): ("refused", "never_tier"),
    ("turn_off", "Server Rack"): ("miss", "no_match"),
    ("turn_on", "Kitchen Counter"): ("ok", None),
}


async def _dry(cottage: Cottage, key: str, action: str, n: int, **targets: str) -> Any:
    arguments = act(action, f"plural-{n}", **targets) | {"dry_run": True}
    answer = await cottage.call(key, "act", arguments)
    return answer.outcome, answer.envelope.get("say"), answer.detail


@pytest.mark.parametrize(
    ("key", "action", "singular", "plural", "area"),
    [
        pytest.param(KITCHEN_NODE_KEY, "turn_on", "Kitchen Ceiling", "kitchen ceilings", None,
                     id="own room, key alone"),
        pytest.param(KITCHEN_NODE_KEY, "turn_on", "Lounge Lamp", "Lounge Lamps", "lounge",
                     id="another room: a witness"),
        pytest.param(LOUNGE_NODE_KEY, "open", "Lounge Blind", "lounge blinds", None,
                     id="a cover: a witness the lounge node cannot give"),
        pytest.param(KITCHEN_NODE_KEY, "turn_on", "Front Door Release", "front door releases",
                     "hallway", id="never"),
        pytest.param(KITCHEN_NODE_KEY, "turn_off", "Server Rack", "server racks", "study",
                     id="out of scope"),
        pytest.param(KITCHEN_NODE_KEY, "turn_on", "Kitchen Counter", "kitchen counters", None,
                     id="a plug and its light twin"),
    ],
)  # fmt: skip
async def test_the_plural_is_answered_exactly_as_the_singular(
    key: str, action: str, singular: str, plural: str, area: str | None
) -> None:
    where = {} if area is None else {"area": area}
    async with open_cottage() as cottage:
        said_singular = await _dry(cottage, key, action, 1, name=singular, **where)
        said_plural = await _dry(cottage, key, action, 2, name=plural, **where)

    assert said_plural == said_singular
    assert said_plural[0] == ANSWERED[action, singular], "the case is what it says it is"


async def test_the_kitchen_tables_are_the_light_called_kitchen_table() -> None:
    async with open_cottage() as cottage:
        await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "on", ids=[KITCHEN_TABLE]))
        answer = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_off", "off", name="Kitchen Tables")
        )

        assert answer.outcome == ("ok", None)
        assert answer.detail["changed"] == [KITCHEN_TABLE]
        assert cottage.state_of(KITCHEN_TABLE) == "off"


async def test_every_light_the_plural_joins_is_acted_on() -> None:
    async with open_cottage(_fairy_lights(2)) as cottage:
        answer = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", name="fairy lights"))

        assert answer.outcome == ("ok", None)
        assert answer.detail["changed"] == FAIRY[:2]


async def test_the_entity_caps_count_what_the_plural_joined() -> None:
    async with open_cottage(_fairy_lights(13)) as cottage:
        answer = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", name="fairy lights"))

        assert answer.outcome == ("refused", "too_many_targets")
        assert {cottage.state_of(light) for light in FAIRY} == {"off"}

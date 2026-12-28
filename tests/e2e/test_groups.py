"""A Home Assistant group is judged, counted, called and audited as its members, never as one."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest

from haso_house.domain import AuditKind, EntityId
from haso_house.testing import KITCHEN_NODE_KEY, Elm, FakeHouse, make_entity
from tests.e2e.harness import Cottage, act, open_cottage

COUNTER = EntityId("light.kitchen_counter")
PAIR = EntityId("light.kitchen_pair")
PAIR_MEMBERS = (Elm.kitchen_ceiling, COUNTER)


def _furnish(house: FakeHouse) -> None:
    every_light = [s.entity_id for s in house.states() if s.entity_id.startswith("light.")]
    assert len(every_light) > 12 and Elm.door_release in every_light  # a NEVER pin among them
    groups: dict[str, list[EntityId] | None] = {
        PAIR: [*PAIR_MEMBERS],
        "light.kitchen_nested": [PAIR, EntityId("light.kitchen_table")],
        "light.kitchen_everything": every_light,
        "light.kitchen_and_door": [Elm.kitchen_ceiling, Elm.door_release],
        "light.kitchen_and_lounge": [Elm.kitchen_ceiling, Elm.lounge_lamp],
        "light.kitchen_and_gone": [Elm.kitchen_ceiling, EntityId("light.removed_last_year")],
        "light.kitchen_loop": [EntityId("light.kitchen_loop"), Elm.kitchen_ceiling],
        "light.kitchen_unavailable": None,  # Home Assistant drops the list with the group
    }
    for group, members in groups.items():
        entity = make_entity(group, area="kitchen", platform="group")
        if members is None:
            house.add_entity(entity, "unavailable")
        else:
            house.add_entity(entity, entity_id=[*members])
    rack = make_entity(
        "light.kitchen_rack", area="kitchen", platform="group", labels=("critical_power",)
    )
    house.add_entity(rack, entity_id=[*PAIR_MEMBERS])  # the label is on the GROUP alone


def _sent(cottage: Cottage) -> list[tuple[str, EntityId]]:
    calls = cottage.house.service_calls
    return sorted(
        (call.service.dotted, entity_id) for call in calls for entity_id in call.entity_ids
    )


@pytest.fixture
async def cottage() -> AsyncGenerator[Cottage]:
    async with open_cottage(_furnish) as running:
        yield running


async def test_a_group_in_the_key_alone_area_is_called_and_audited_as_its_members(
    cottage: Cottage,
) -> None:
    answer = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[PAIR]))

    assert answer.outcome == ("ok", None)
    assert _sent(cottage) == [("light.turn_on", member) for member in PAIR_MEMBERS]
    assert cottage.records(AuditKind.EXECUTION)[-1].entity_ids == PAIR_MEMBERS  # the true trail
    undone = await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"})
    assert undone.outcome == ("ok", None)  # what is remembered is each MEMBER's state before
    assert _sent(cottage)[:2] == [("light.turn_off", member) for member in PAIR_MEMBERS]


@pytest.mark.parametrize(
    ("group", "outcome"),
    [
        ("light.kitchen_nested", ("ok", None)),  # three lights, through a group in a group
        ("light.kitchen_loop", ("ok", None)),  # a group that lists itself is its other members
        # Members beyond the key's reach make the group out of scope, before it is counted.
        ("light.kitchen_everything", ("miss", "no_match")),
        ("light.kitchen_and_door", ("refused", "never_tier")),
        ("light.kitchen_rack", ("refused", "never_tier")),
        ("light.kitchen_and_lounge", ("needs_confirmation", "witness_required")),
        ("light.kitchen_and_gone", ("miss", "no_match")),  # a member the mirror does not know
        ("light.kitchen_unavailable", ("miss", "no_match")),  # no member list: fail closed
    ],
)
async def test_the_members_decide_what_a_group_costs_and_nothing_runs_without_them(
    cottage: Cottage, group: str, outcome: tuple[str, str | None]
) -> None:
    answer = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[group]))

    assert answer.outcome == outcome
    sent = [entity_id for _, entity_id in _sent(cottage)]
    assert group not in sent and Elm.door_release not in sent
    assert bool(sent) == (outcome == ("ok", None))

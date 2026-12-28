"""A Home Assistant group stands for its members, all the way down, or for nothing at all."""

from __future__ import annotations

import pytest

from haso_house.domain import EntityId, EntityState, HaConnectionId, HouseSnapshot, JsonValue
from haso_house.policy.rules import group_leaves
from haso_house.testing import ELM_EPOCH, make_entity

A, B, C = (f"light.kitchen_{letter}" for letter in "abc")
CHAIN = [f"light.chain_{depth:02}" for depth in range(70)]
"""Seventy groups, each holding the next: nothing a person builds, and nothing to walk for ever."""

LISTED: dict[str, JsonValue] = {
    "light.pair": [B, A],
    "light.nested": ["light.pair", C],
    "light.lists_itself": ["light.lists_itself", A],
    "light.and_gone": [A, "light.removed_last_year"],
    "light.a_bare_string": A,
    "light.holds_a_number": [A, 7],
    "light.empty": [],
    "light.unavailable": None,  # Home Assistant drops the list together with the group
    **{group: [inner] for group, inner in zip(CHAIN, [*CHAIN[1:], A], strict=True)},
}
"""Each group of the house below, and what its state lists under `entity_id`."""


def house() -> HouseSnapshot:
    lights = [make_entity(entity_id, area="kitchen", platform="hue") for entity_id in (A, B, C)]
    groups = [make_entity(group, area="kitchen", platform="group") for group in LISTED]
    stateless = make_entity("light.never_reported", area="kitchen", platform="group")
    states = [
        EntityState(
            EntityId(group),
            "unavailable" if members is None else "on",
            ELM_EPOCH,
            ELM_EPOCH,
            {} if members is None else {"entity_id": members},
        )
        for group, members in LISTED.items()
    ]
    return HouseSnapshot.build(
        entities=[*lights, *groups, stateless],
        areas=(),
        states=states,
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("connection-1"),
    )


@pytest.mark.parametrize(
    ("targets", "leaves"),
    [
        pytest.param((A,), (A,), id="a plain light is itself"),
        pytest.param(("light.pair",), (A, B), id="a pair, in entity id order"),
        pytest.param(("light.nested",), (A, B, C), id="a group in a group"),
        pytest.param(("light.lists_itself",), (A,), id="a group that lists itself"),
        pytest.param(("light.pair", A, "light.nested"), (A, B, C), id="each member once"),
        pytest.param((CHAIN[10],), (A,), id="sixty groups deep"),
        # Whatever cannot be read IN FULL is nothing to act on: never the members that were found.
        pytest.param((CHAIN[0],), None, id="runaway nesting"),
        pytest.param(("light.and_gone",), None, id="a member the snapshot does not know"),
        pytest.param(("light.a_bare_string",), None, id="a member list that is a bare string"),
        pytest.param(("light.holds_a_number",), None, id="a member that is no entity id"),
        pytest.param(("light.empty",), None, id="an empty member list"),
        pytest.param(("light.unavailable",), None, id="an unavailable group"),
        pytest.param(("light.never_reported",), None, id="a group with no state at all"),
        pytest.param((A, "light.and_gone"), None, id="one unreadable group spoils the request"),
    ],
)
def test_a_group_is_replaced_by_its_members_or_the_whole_request_is_unreadable(
    targets: tuple[str, ...], leaves: tuple[str, ...] | None
) -> None:
    snapshot = house()
    named = [snapshot.entities[EntityId(entity_id)] for entity_id in targets]

    found = group_leaves(snapshot, named)

    assert (None if found is None else tuple(e.entity_id for e in found.members)) == leaves


def test_the_groups_met_on_the_way_are_told_for_the_owner_may_have_labelled_one() -> None:
    snapshot = house()

    found = group_leaves(snapshot, [snapshot.entities[EntityId("light.nested")]])

    assert found is not None
    assert [group.entity_id for group in found.groups] == ["light.nested", "light.pair"]

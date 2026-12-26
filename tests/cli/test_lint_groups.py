"""What `lint` says of a Home Assistant GROUP the owner's files or labels name.

A group is judged as its members, so a clamp on it does nothing at all, a `shared` pin of it lets a
client find it and no more, and what stands on the group itself (`critical_power`, `haso_witness`,
an entry under `never`) leaves each member open to a request that names the member or its room.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    WITNESS_LABEL,
    ClampKind,
    ClientEntry,
    JsonValue,
    NeverRule,
    NumericClamp,
)
from haso_house.testing import Elm, make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

STRIP = make_entity("light.server_strip", platform="group", labels=("critical_power",))
COUNTER = "light.kitchen_counter"
# Two lights to protect: lint has an error of its own for one that an audited scene sets.
IN_NO_SCENE = ("light.hallway_ceiling", "light.bedroom_lamp")


async def _lint(haso: CommandLine) -> tuple[int, list[str]]:
    """The exit code, and every line about the group."""
    ended = await haso("lint")
    return ended.code, [line for line in ended.out.splitlines() if "server_strip" in line]


async def test_lint_names_the_members_that_critical_power_on_their_group_does_not_protect(
    haso: CommandLine,
) -> None:
    ceiling = haso.house.registries().entities
    labelled = next(entity for entity in ceiling if entity.entity_id == IN_NO_SCENE[0])
    haso.house.update_entity(replace(labelled, labels=STRIP.labels))
    haso.house.add_entity(STRIP, entity_id=[IN_NO_SCENE[0], COUNTER])

    assert await _lint(haso) == (
        cli.EXIT_OK,
        [
            "warning: light.server_strip: critical_power on a group refuses only a request that "
            f"goes through the group; label its members, or their devices, too: {COUNTER}"
        ],
    )


async def test_lint_says_when_the_members_of_such_a_group_cannot_be_read(
    haso: CommandLine,
) -> None:
    haso.house.add_entity(STRIP, "unavailable")  # Home Assistant drops the list with the group

    _, about = await _lint(haso)

    assert [line.endswith("too: it lists none now") for line in about] == [True]


@pytest.mark.parametrize("members", [IN_NO_SCENE[:1], IN_NO_SCENE])
async def test_a_group_whose_members_all_carry_the_label_is_nothing_to_warn_of(
    haso: CommandLine, members: tuple[str, ...]
) -> None:
    for entity in haso.house.registries().entities:
        if entity.entity_id in members:
            haso.house.update_entity(replace(entity, labels=STRIP.labels))
    haso.house.add_entity(STRIP, entity_id=[*members])

    assert await _lint(haso) == (cli.EXIT_OK, [])


async def test_a_clamp_pinned_to_a_group_is_a_problem_because_it_bounds_nothing(
    haso: CommandLine,
) -> None:
    group = replace(STRIP, labels=frozenset())
    haso.house.add_entity(group, entity_id=[COUNTER])
    clamp = NumericClamp("elm.dim", ClampKind.SET_BRIGHTNESS, 0.0, 30.0, entity=group.ref)
    haso.policy = replace(haso.policy, clamps=(*haso.policy.clamps, clamp))

    ended = await haso("lint")

    assert ended.code == cli.EXIT_FINDINGS
    assert ended.out.splitlines()[0] == (
        f"{haso.root / 'policy.yaml'}: clamp elm.dim: entity light/group/{group.ref.unique_id} is "
        "a group, so it bounds nothing: pin it to each member"
    )


async def test_a_pin_under_never_of_a_group_names_the_members_it_leaves_open(
    haso: CommandLine,
) -> None:
    group = replace(STRIP, labels=frozenset())
    haso.house.add_entity(group, entity_id=[Elm.door_release, COUNTER])  # one is pinned itself
    pin = NeverRule("elm.strip", platform="group", unique_id=group.ref.unique_id)
    haso.policy = replace(haso.policy, never=(*haso.policy.never, pin))

    assert await _lint(haso) == (
        cli.EXIT_OK,
        [
            "warning: light.server_strip: never elm.strip on a group refuses only a request that "
            f"goes through the group; pin its members too: {COUNTER}"
        ],
    )


async def test_haso_witness_on_a_group_names_the_members_that_move_without_the_press(
    haso: CommandLine,
) -> None:
    asked = replace(STRIP, labels=frozenset({WITNESS_LABEL}))
    labelled = make_entity("light.kitchen_nightlight", area="kitchen", labels=(WITNESS_LABEL,))
    haso.house.add_entity(labelled)
    haso.house.add_entity(asked, entity_id=[COUNTER, labelled.entity_id, Elm.door_release])

    assert await _lint(haso) == (
        cli.EXIT_OK,
        [
            "warning: light.server_strip: haso_witness on a group asks for the press only when a "
            "request goes through the group; these move without it by name, by a room the group is "
            f"not in and by `undo`: {COUNTER}"
        ],
    )


@pytest.mark.parametrize(
    ("members", "beyond"),
    [
        ([COUNTER, Elm.lounge_lamp], Elm.lounge_lamp),
        # Within the key's reach already: the pin is what lets the client FIND a group that stands
        # in no room, and taking it away would hide it.
        ([COUNTER, Elm.kitchen_ceiling], None),
        ([], "it lists none now"),
    ],
    ids=["a member beyond the key", "every member within it", "unavailable"],
)
async def test_a_shared_pin_of_a_group_is_warned_of_only_for_the_members_it_does_not_open(
    haso: CommandLine, members: list[str], beyond: str | None
) -> None:
    group = replace(STRIP, labels=frozenset())
    listed: dict[str, JsonValue] = {"entity_id": [*members]} if members else {}
    haso.house.add_entity(group, "on", **listed)
    kitchen, *others = haso.clients.entries
    shared = replace(kitchen.client.key_alone, shared=frozenset({group.ref}))
    entry = ClientEntry(replace(kitchen.client, key_alone=shared), kitchen.keys)
    haso.clients = replace(haso.clients, entries=(entry, *others))

    warning = (
        "warning: client kitchen-node: key_alone.shared light.server_strip is a group: the pin "
        "lets the client find it, and opens none of its members; pin those that its key alone "
        f"does not reach: {beyond}"
    )
    assert await _lint(haso) == (cli.EXIT_OK, [] if beyond is None else [warning])

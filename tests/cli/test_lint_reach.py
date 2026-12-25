"""What `lint` says of names, labels and caps that do less than whoever wrote them down expects.

A misspelt label opens or protects nothing and reads as if it did. Only one that a client is to
REACH by is an error: an owner may forbid what the house does not have yet, and the rest works as
the contract says it does.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    CRITICAL_LABEL,
    PRIVATE_LABEL,
    WITNESS_LABEL,
    Area,
    AreaId,
    ClientEntry,
    EntityLimits,
    KeyAloneScope,
    LabelId,
    ManyWithoutWitness,
    NeverRule,
    SoftConfirmPolicy,
    WitnessScope,
)
from haso_house.testing import Elm, make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

NIGHT = LabelId("no_voice_at_night")
RADIATOR = make_entity("climate.landing_radiator")


def _kitchen_node(haso: CommandLine, **changed: Any) -> None:
    kitchen, *others = haso.clients.entries
    entry = ClientEntry(replace(kitchen.client, **changed), kitchen.keys)
    haso.clients = replace(haso.clients, entries=(entry, *others))


async def _lint(haso: CommandLine, about: str) -> tuple[int, list[str]]:
    """The exit code, and every line that holds `about`."""
    ended = await haso("lint")
    return ended.code, [line for line in ended.out.splitlines() if about in line]


# ---------------------------------------------------------------------------------------- labels


@pytest.mark.parametrize("worn", [False, True], ids=["misspelt", "on-a-lamp"])
async def test_a_label_a_client_reaches_by_that_nothing_wears_is_a_problem(
    haso: CommandLine, worn: bool
) -> None:
    _kitchen_node(haso, witness_scope=WitnessScope(labels=frozenset({NIGHT})))
    if worn:
        haso.house.add_entity(make_entity("light.snug_lamp", labels=(NIGHT,)))

    code, about = await _lint(haso, NIGHT)

    nothing = "is on nothing in the house, so it opens nothing"
    expected = (
        f"{haso.root / 'clients.yaml'}: client kitchen-node: witness_scope.labels {NIGHT} {nothing}"
    )
    assert (code, about) == ((cli.EXIT_OK, []) if worn else (cli.EXIT_FINDINGS, [expected]))


async def test_haso_witness_on_nothing_is_only_a_warning_since_the_examples_list_it_first(
    haso: CommandLine,
) -> None:
    assert await _lint(haso, WITNESS_LABEL) == (
        cli.EXIT_OK,
        [
            "warning: the label haso_witness, listed under witness_scope.labels of kitchen-node, "
            "is on nothing in the house: nothing asks for the press because of it"
        ],
    )

    haso.house.add_entity(make_entity("light.snug_lamp", labels=(WITNESS_LABEL,)))

    assert await _lint(haso, WITNESS_LABEL) == (cli.EXIT_OK, [])


async def test_a_label_that_protects_things_does_nothing_on_an_area_and_lint_says_so(
    haso: CommandLine,
) -> None:
    labels = frozenset({LabelId(CRITICAL_LABEL), PRIVATE_LABEL, NIGHT, LabelId("ground_floor")})
    haso.house.add_area(Area(AreaId("pantry"), "Pantry", labels=labels))
    rule = NeverRule("elm.night", label=NIGHT)
    haso.policy = replace(haso.policy, never=(*haso.policy.never, rule))

    code, about = await _lint(haso, "area pantry")

    said = "on an area does nothing: put it on the things in it, or on their devices"
    assert code == cli.EXIT_OK
    assert about == [  # not of `ground_floor`, which means nothing to this server anywhere
        f"warning: area pantry: the label {CRITICAL_LABEL} {said}",
        f"warning: area pantry: the label {PRIVATE_LABEL} {said}",
        f"warning: area pantry: the label {NIGHT} {said}",
    ]


@pytest.mark.parametrize(
    ("rule", "fits"),
    [
        (NeverRule("elm.mine", label=NIGHT), False),
        (NeverRule("elm.mine", domain="fan"), False),
        (NeverRule("elm.mine", domain="vacuum"), True),
    ],
    ids=["a-misspelt-label", "a-kind-not-owned-yet", "a-kind-of-the-house"],
)
async def test_a_never_entry_about_a_kind_that_fits_nothing_is_a_warning(
    haso: CommandLine, rule: NeverRule, fits: bool
) -> None:
    haso.policy = replace(haso.policy, never=(*haso.policy.never, rule))

    warning = "warning: never elm.mine: fits nothing in the house, so it forbids nothing now"
    assert await _lint(haso, "elm.mine") == (cli.EXIT_OK, [] if fits else [warning])


# ----------------------------------------------------------------------------- the whole house


async def _outcome(haso: CommandLine) -> object:
    """What policy says to the kitchen node about turning off everything of the radiator's kind."""
    action = {"action": "turn_off", "targets": {"area": "*", "domain": "climate"}}
    ended = await haso("policy-explain", "--client", "kitchen-node", "--action", json.dumps(action))
    return json.loads(ended.out)["detail"].get("reason")


@pytest.mark.parametrize(
    ("scopes", "named"),
    [
        ({"key_alone": KeyAloneScope(all_areas=True)}, True),
        ({"witness_scope": WitnessScope(all_areas=True)}, True),
        ({"key_alone": KeyAloneScope(all_areas=True, shared=frozenset({RADIATOR.ref}))}, False),
        ({"key_alone": KeyAloneScope(all_areas=True, domains=frozenset({"light"}))}, False),
        ({}, False),
    ],
    ids=["key-alone", "with-the-press", "pinned", "of-another-kind", "two-rooms"],
)
async def test_lint_names_the_thing_without_a_room_that_all_areas_leaves_out(
    haso: CommandLine, scopes: dict[str, Any], named: bool
) -> None:
    haso.house.add_entity(RADIATOR)
    _kitchen_node(haso, **scopes)

    code, about = await _lint(haso, "takes in nothing that stands in no room")

    # Not the garage door, which no room would open, nor the camera and the sensor out of doors.
    assert code == cli.EXIT_OK
    assert about == (
        [
            "warning: client kitchen-node: `areas: all` takes in nothing that stands in no room, "
            'and one such thing puts "turn off all the lights", or all of its kind, out of scope '
            "as a whole; give each a room in Home Assistant: climate.landing_radiator"
        ]
        if named
        else []
    )


async def test_what_could_not_be_read_is_named_so_that_somebody_mends_it(haso: CommandLine) -> None:
    assert await _lint(haso, "left out") == (cli.EXIT_OK, [])

    haso.house.garble(Elm.lounge_lamp)
    haso.house.garble(Elm.kitchen_ceiling)

    # No other line can tell: a thing that is left out has no name here, no room and no label.
    _, (line,) = await _lint(haso, "left out")
    assert line.startswith("warning: left out of the house, because Home Assistant gives no ")
    assert line.endswith(f": {Elm.kitchen_ceiling}, {Elm.lounge_lamp}")


async def test_the_whole_house_is_out_of_scope_for_as_long_as_one_thing_has_no_room(
    haso: CommandLine,
) -> None:
    _kitchen_node(haso, key_alone=KeyAloneScope(all_areas=True))
    assert await _outcome(haso) != "out_of_scope"

    haso.house.add_entity(RADIATOR)

    assert await _outcome(haso) == "out_of_scope"


@pytest.mark.parametrize(
    ("limits", "warned"),
    [
        (EntityLimits(6, 64), True),
        (EntityLimits(6, 32), False),
        (EntityLimits(6, 64, ManyWithoutWitness.REFUSE), False),
    ],
    ids=["beyond-a-yes", "within-a-yes", "never-asked"],
)
async def test_a_cap_above_what_a_yes_opens_is_warned_of_with_the_clients_that_only_say_yes(
    haso: CommandLine, limits: EntityLimits, warned: bool
) -> None:
    haso.policy = replace(haso.policy, limits=limits)

    # Not kitchen-node, which has the button, nor the laptop, which may not act,
    # nor the retired node, whose key opens nothing.
    warning = (
        "warning: limits.witness_max_entities 64 holds for a press of the button only: a yes "
        "opens 32 things at most, and more are refused to a client with no witness: "
        "lounge-node"
    )
    assert await _lint(haso, "witness_max_entities") == (cli.EXIT_OK, [warning] if warned else [])


# --------------------------------------------------------------- the question over playing media


@pytest.mark.parametrize("asked", [SoftConfirmPolicy(), SoftConfirmPolicy(when_no_wake_word=False)])
async def test_a_question_that_waits_for_a_claim_no_voice_node_sends_is_warned_of_once(
    haso: CommandLine, asked: SoftConfirmPolicy
) -> None:
    haso.policy = replace(haso.policy, soft_confirm=asked)  # on, though no file has to say so

    code, about = await _lint(haso, "when_media_playing")

    assert code == cli.EXIT_OK
    assert len(about) == 1, "once for policy.yaml, not once for each client"
    assert about[0].startswith("warning: soft_confirm.when_media_playing ")
    assert "`media_playing`" in about[0], "it names the claim a client would have to send"
    assert "the voice node does not send it" in about[0]


async def test_the_warning_goes_once_the_owner_switches_that_question_off(
    haso: CommandLine,
) -> None:
    haso.policy = replace(haso.policy, soft_confirm=SoftConfirmPolicy(when_media_playing=False))

    assert await _lint(haso, "media") == (cli.EXIT_OK, [])

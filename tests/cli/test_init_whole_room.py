"""What the drafts of `haso-mcp init` do with a request for the whole room, asked of the server.

`reach` lists one light at a time, and "turn off the lights" asks for all that a room holds: one of
them out of reach refuses the request, and so do more than policy lets a request touch. The drafts
say both, with the way out, and here the REAL server runs on them to show that what they say is so.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from pathlib import Path

import pytest

from haso_house.domain import AreaId, EntityId, JsonValue, Recognition, RecognitionSource
from haso_house.keys import generate_key
from haso_house.testing import Elm, FakeHouse, make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine
from tests.cli.drafts import (
    clients_of,
    drafted,
    policy_of,
    reached,
    server_on,
    switched_on,
    with_a_key,
)
from tests.e2e.harness import Cottage, act, open_cottage

type Furnish = Callable[[FakeHouse], None]

DIMS: list[JsonValue] = ["brightness"]
KITCHEN = {"light.kitchen_ceiling", "light.kitchen_counter", "light.kitchen_table"}


@contextlib.asynccontextmanager
async def _served(out: Path, furnish: Furnish) -> AsyncGenerator[tuple[Cottage, str]]:
    """The server on the drafts in `out`, with a key put where their note shows it."""
    key, stored = generate_key()
    clients = with_a_key((out / "clients.yaml").read_text(), f'  - sha256: "{stored}"')
    policy = policy_of((out / "policy.yaml").read_text())
    async with open_cottage(furnish, clients_of(clients), policy=policy) as cottage:
        yield cottage, key


async def _asked_for_the_room(
    cottage: Cottage, key: str, room: str
) -> tuple[tuple[str | None, str | None], set[str]]:
    """How "turn off the lights" of `room` is answered, and what it changed."""
    answer = await cottage.call(key, "act", act("turn_off", area=room))
    return answer.outcome, set(answer.detail.get("changed", ()))


def _plug_behind_a_panel(house: FakeHouse) -> None:
    """A light of the kitchen that shows a group of switches, and one of them is protected."""
    house.add_entity(make_entity("switch.plug_7", labels=("critical_power",)), "on")
    group = make_entity("switch.all_plugs", platform="group")
    house.add_entity(group, "on", entity_id=["switch.plug_7"])
    light = make_entity("light.panel_3", area="kitchen", platform="switch_as_x")
    house.add_entity(replace(light, shows=group), "on", supported_color_modes=["onoff"])


def _in_one_line(text: str) -> str:
    """The notes of a draft without the ends of their lines."""
    return " ".join(text.replace("#", " ").split())


def _nothing(_house: FakeHouse) -> None:
    pass


def _light(entity_id: str, *labels: str, platform: str = "demo", members: object = None) -> Furnish:
    """A light of the kitchen that dims, with `labels`, or one that stands for `members`."""

    def furnish(house: FakeHouse) -> None:
        light = make_entity(entity_id, area="kitchen", labels=labels, platform=platform)
        listed = {} if members is None else {"entity_id": members}
        house.add_entity(light, "on", supported_color_modes=DIMS, **listed)  # type: ignore[arg-type]

    return furnish


# --------------------------------------------------------- a light that the key does not reach


@pytest.mark.parametrize(
    ("room", "furnish", "in_the_way", "answered"),
    [
        ("hallway", _nothing, "light.front_door_release", ("refused", "never_tier")),
        (
            "kitchen",
            _light("light.kitchen_freezer", "critical_power"),
            "light.kitchen_freezer",
            ("refused", "never_tier"),
        ),
        (
            "kitchen",
            _light("light.kitchen_heat", "haso_witness"),
            "light.kitchen_heat",
            ("refused", "witness_unavailable"),
        ),
        (
            "kitchen",
            _light("light.downstairs", platform="group", members=[*KITCHEN, "light.lounge_lamp"]),
            "light.downstairs",
            ("miss", "no_match"),
        ),
        (
            "kitchen",
            _light("light.downstairs", platform="group"),
            "light.downstairs",
            ("miss", "no_match"),
        ),
        (
            "kitchen",
            _light("light.kit", "haso_witness", platform="group", members=[*KITCHEN]),
            "light.kit",
            ("refused", "witness_unavailable"),
        ),
        ("kitchen", _plug_behind_a_panel, "light.panel_3", ("refused", "never_tier")),
    ],
    ids=[
        "kept out",
        "critical",
        "witness",
        "group of another room too",
        "group that says nothing",
        "group with a label of its own",
        "shows a group with a protected plug in it",
    ],
)
async def test_a_light_out_of_reach_refuses_the_whole_room_and_every_report_names_it(
    haso: CommandLine,
    room: str,
    furnish: Furnish,
    in_the_way: str,
    answered: tuple[str, str],
) -> None:
    furnish(haso.house)
    out = await drafted(haso, "--room", room)
    told = (await haso("init", "--out", str(haso.root / "text"), "--room", room)).out
    as_json = await haso("init", "--out", str(haso.root / "json"), "--room", room, "--json")

    def moved(house: FakeHouse) -> None:  # the way out that all of them name
        furnish(house)
        (light,) = [e for e in house.registries().entities if e.entity_id == in_the_way]
        house.update_entity(replace(light, area_id=AreaId("study")))

    lamps = await reached(haso, out)
    async with _served(out, furnish) as (cottage, key):
        assert await _asked_for_the_room(cottage, key, room) == (answered, set())
        alone = await cottage.call(key, "act", act("turn_off", "turn-2", ids=[min(lamps)]))
        assert alone.outcome == ("ok", None), "one lamp by name still works"
    async with _served(out, moved) as (cottage, key):
        assert await _asked_for_the_room(cottage, key, room) == (("ok", None), lamps)
    assert json.loads(as_json.out)["in_the_way"] == [in_the_way]
    for text in (told, _in_one_line((out / "clients.yaml").read_text())):
        assert f"ive an area of its own in Home Assistant to {in_the_way}: " in text
        assert '("turn off the lights") is refused' in text
        may_be_a_lamp = "once its line under `never` in policy.yaml is deleted" in text
        assert may_be_a_lamp == (in_the_way == Elm.door_release), "the others have no such line"


async def test_the_sentence_itself_is_refused_too_and_the_door_stays_shut(
    haso: CommandLine,
) -> None:
    def understood(house: FakeHouse) -> None:
        lights = (Elm.hallway_ceiling, EntityId("light.hallway_porch"), Elm.door_release)
        heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOff", candidates=lights)
        house.script_sentence("turn off the lights", heard)

    out = await drafted(haso, "--room", "hallway")

    async with _served(out, understood) as (cottage, key):
        said = {"text": "turn off the lights", "idempotency_key": "turn-1"}
        answer = await cottage.call(key, "handle_utterance", said)

        assert answer.outcome == ("refused", "never_tier")
        assert cottage.house.service_calls == []


async def test_a_light_seen_to_be_a_lamp_joins_the_room_once_its_line_is_deleted(
    haso: CommandLine,
) -> None:
    def furnish(house: FakeHouse) -> None:
        house.add_entity(make_entity("light.garage_strip", area="kitchen"), "on")

    furnish(haso.house)
    out = await drafted(haso, "--room", "kitchen")
    policy = out / "policy.yaml"
    text = policy.read_text()
    assert "a request for that whole room is refused" in _in_one_line(text)
    (line,) = [line for line in text.splitlines() if '"elm-garage-strip"' in line]
    policy.write_text(text.replace(f"{line}\n", ""))

    async with _served(out, furnish) as (cottage, key):
        asked = await _asked_for_the_room(cottage, key, "kitchen")

    assert asked == (("ok", None), {*KITCHEN, "light.garage_strip"})


def _groups(house: FakeHouse) -> None:
    """A group of the kitchen's own lamps, and a group of that group."""
    _light("light.kitchen_all", platform="group", members=sorted(KITCHEN))(house)
    _light("light.kitchen_any", platform="group", members=["light.kitchen_all"])(house)


@pytest.mark.parametrize(
    "furnish", [_nothing, _groups], ids=["the demo house", "groups of its own"]
)
async def test_a_room_with_nothing_in_the_way_is_switched_as_a_whole_and_nothing_is_said_of_it(
    haso: CommandLine, furnish: Furnish
) -> None:
    furnish(haso.house)
    out = await drafted(haso, "--room", "kitchen")
    as_json = await haso("init", "--out", str(haso.root / "json"), "--room", "kitchen", "--json")

    async with _served(out, furnish) as (cottage, key):
        assert await _asked_for_the_room(cottage, key, "kitchen") == (("ok", None), KITCHEN)
    assert json.loads(as_json.out)["in_the_way"] == []
    assert "turn off the lights" not in (out / "clients.yaml").read_text() + as_json.out


# ------------------------------------------------------------------ more lights than one request


def _more_lights(total: int) -> Furnish:
    """A kitchen of `total` lights that dim."""

    def furnish(house: FakeHouse) -> None:
        for number in range(total - len(KITCHEN)):
            _light(f"light.kitchen_spot_{number}")(house)

    return furnish


@pytest.mark.parametrize(
    ("lights", "as_drafted", "line"),
    [
        (6, ("ok", None), None),
        (
            7,
            ("needs_confirmation", "soft_confirmation_required"),
            "limits: {key_alone_max_entities: 7, witness_max_entities: 12}",
        ),
        (
            12,
            ("needs_confirmation", "soft_confirmation_required"),
            "limits: {key_alone_max_entities: 12, witness_max_entities: 12}",
        ),
        (
            13,
            ("refused", "too_many_targets"),
            "limits: {key_alone_max_entities: 13, witness_max_entities: 13}",
        ),
        (
            32,
            ("refused", "too_many_targets"),
            "limits: {key_alone_max_entities: 32, witness_max_entities: 32}",
        ),
    ],
)
async def test_a_room_of_many_lights_gets_the_line_that_lets_one_request_switch_them(
    haso: CommandLine, lights: int, as_drafted: tuple[str, str | None], line: str | None
) -> None:
    furnish = _more_lights(lights)
    furnish(haso.house)
    out = await drafted(haso, "--room", "kitchen")
    as_json = await haso("init", "--out", str(haso.root / "json"), "--room", "kitchen", "--json")
    policy = out / "policy.yaml"

    async with _served(out, furnish) as (cottage, key):
        assert (await _asked_for_the_room(cottage, key, "kitchen"))[0] == as_drafted
    written = [one for one in policy.read_text().splitlines() if one.startswith("#limits:")]
    assert written == ([] if line is None else [f"#{line}"])
    told = [step for step in json.loads(as_json.out)["next"] if f"all {lights} lights" in step]
    assert len(told) == len(written)
    now = "it is refused" if as_drafted[0] == "refused" else "it is asked about first"
    assert all(step.startswith("switch on the line `limits`") and now in step for step in told)
    policy.write_text(switched_on(policy.read_text()))
    async with _served(out, furnish) as (cottage, key):
        outcome, changed = await _asked_for_the_room(cottage, key, "kitchen")
        assert (outcome, len(changed)) == (("ok", None), lights)


async def test_a_room_of_more_lights_than_any_policy_allows_is_told_so_without_a_line(
    haso: CommandLine,
) -> None:
    _more_lights(33)(haso.house)
    out = await drafted(haso, "--room", "kitchen")
    text = (out / "policy.yaml").read_text()

    assert "#limits:" not in text
    assert "a key alone never switches more than 32" in _in_one_line(text)
    linted = await haso("lint", environ=server_on(haso, out))
    assert linted.code == cli.EXIT_OK

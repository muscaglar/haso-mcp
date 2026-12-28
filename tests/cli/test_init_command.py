"""`haso-mcp init`: three drafts that load, lint clean and reach the lights of one room alone.

What is read back is read as a server reads it: by `lint` and `reach`, from the files on disk.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import Area, AreaId, ClientKind, LabelId, Scope
from haso_house.testing import make_entity
from haso_mcp.app import cli, init_command
from haso_mcp.app.container import Overrides
from haso_mcp.app.house_survey import Survey
from tests.cli.conftest import CommandLine
from tests.cli.drafts import (
    NEEDED,
    clients_of,
    drafted,
    household_of,
    policy_of,
    reached,
    server_on,
    switched_on,
    with_a_key,
)
from tests.ha_link.harness import area_row, entity_row, state_json
from tests.ha_link.scripted_transport import ScriptedTransport

LIGHTS = {
    "hallway": {"light.hallway_ceiling", "light.hallway_porch"},
    "kitchen": {"light.kitchen_ceiling", "light.kitchen_counter", "light.kitchen_table"},
    "lounge": {"light.lounge_ceiling", "light.lounge_lamp", "light.lounge_shelf"},
    "study": {"light.study_ceiling", "light.study_desk"},
    "bedroom": {"light.bedroom_ceiling", "light.bedroom_lamp", "light.bedroom_wardrobe"},
}
"""Every room of Elm Cottage. The hallway's `light.front_door_release` opens the front door."""

FILES = ["clients.yaml", "household.yaml", "policy.yaml"]


def _left_in(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


# ------------------------------------------------------------------- what the drafts are worth


@pytest.mark.parametrize("room", LIGHTS)
async def test_the_drafts_of_a_room_lint_clean_and_reach_its_lights_and_nothing_else(
    haso: CommandLine, room: str
) -> None:
    out = await drafted(haso, "--room", room)

    assert _left_in(out) == FILES
    assert await reached(haso, out) == LIGHTS[room]
    linted = await haso("lint", environ=server_on(haso, out))
    assert linted.code == cli.EXIT_OK
    assert "no problems found: 1 client" in linted.out


async def test_the_drafted_client_is_one_voice_node_that_nobody_can_call_as_yet(
    haso: CommandLine,
) -> None:
    text = ((await drafted(haso, "--room", "kitchen")) / "clients.yaml").read_text()

    (entry,) = clients_of(text).entries
    assert entry.keys == ()
    client = entry.client
    assert (client.client_id, client.kind, client.area) == (
        "kitchen-node",
        ClientKind.VOICE,
        "kitchen",
    )
    assert client.scopes == {Scope.HOUSE_ACT, Scope.HOUSE_READ, Scope.NODE_SELF}
    assert (client.key_alone.areas, client.key_alone.domains) == ({"kitchen"}, {"light"})
    assert not (client.key_alone.shared or client.witness_scope.areas or client.witness_pin)


async def test_a_key_put_where_the_draft_shows_is_a_key_of_the_client(haso: CommandLine) -> None:
    text = ((await drafted(haso)) / "clients.yaml").read_text()
    line = (await haso("keygen")).out.splitlines()[-1]

    (entry,) = clients_of(with_a_key(text, line)).entries

    assert [key.sha256 for key in entry.keys] == re.findall(r"[0-9a-f]{64}", line)


async def test_nothing_is_switched_on_in_the_drafts_but_the_room_and_what_is_kept_out(
    haso: CommandLine,
) -> None:
    out = await drafted(haso, "--room", "hallway")

    policy = policy_of((out / "policy.yaml").read_text())
    assert (policy.routines, policy.audited_scenes, policy.clamps) == ((), frozenset(), ())
    assert (policy.weather, policy.location, policy.max_agent_scenes) == (None, None, None)
    assert [rule.unique_id for rule in policy.never] == ["elm-door-release"]
    household = household_of((out / "household.yaml").read_text())
    assert household == household_of("")


async def test_each_line_of_what_is_kept_out_can_be_deleted_the_last_one_too(
    haso: CommandLine,
) -> None:
    haso.house.add_entity(make_entity("light.gate", area="study"), "off")
    policy = (await drafted(haso)) / "policy.yaml"

    for left in (["elm-gate"], []):  # as its note says: a line whose light is a lamp after all
        text = re.sub(r"\n  \{id: draft\.not_a_lamp_\d+, .*", "", policy.read_text(), count=1)
        policy.write_text(text)
        assert [rule.unique_id for rule in policy_of(text).never] == left

    linted = await haso("lint", environ=server_on(haso, policy.parent))
    assert linted.code == cli.EXIT_OK, linted.err


async def test_a_light_kept_out_in_no_room_stays_refused_when_it_is_given_the_room(
    haso: CommandLine,
) -> None:
    haso.house.add_entity(make_entity("light.back_door_release"), "off")
    out = await drafted(haso, "--room", "kitchen")

    haso.house.update_entity(make_entity("light.back_door_release", area="kitchen"))

    assert await reached(haso, out) == LIGHTS["kitchen"]


async def test_a_light_that_opens_a_door_is_refused_to_a_key_the_owner_widens_later(
    haso: CommandLine,
) -> None:
    out = await drafted(haso, "--room", "kitchen")  # and the door release stands in the hallway
    clients = out / "clients.yaml"
    widened = clients.read_text().replace('areas: ["kitchen"]', "areas: all")
    assert widened.count("areas: all") == 1
    clients.write_text(widened)

    now = await reached(haso, out)

    assert now == set[str]().union(*LIGHTS.values()), "and not light.front_door_release"


async def test_every_candidate_switched_on_as_the_draft_says_loads_and_is_what_it_names(
    haso: CommandLine,
) -> None:
    haso.house.add_entity(make_entity("calendar.family", platform="caldav"), "off")
    haso.house.add_entity(make_entity("todo.shopping_list", platform="shopping_list"), "3")
    out = await drafted(haso, "--room", "kitchen")

    for name in FILES:
        (out / name).write_text(switched_on((out / name).read_text()))

    linted = await haso("lint", environ=server_on(haso, out))
    assert linted.code == cli.EXIT_OK, linted.out
    policy = policy_of((out / "policy.yaml").read_text())
    assert [(r.routine_id, r.script.unique_id, r.say, r.key_alone) for r in policy.routines] == [
        ("fountain_off", "elm-fountain-off", "Done.", False),
        ("goodnight", "elm-goodnight", "Done.", False),
        ("restart_home_assistant", "elm-restart-home-assistant", "Done.", False),
        ("welcome_home", "elm-welcome-home", "Done.", False),
    ]
    assert {scene.unique_id for scene in policy.audited_scenes} == {
        "elm-kitchen-cooking",
        "elm-lounge-movie",
    }
    household = household_of((out / "household.yaml").read_text())
    assert household.calendar is not None and household.todo is not None
    assert [ref.unique_id for ref in household.calendar.calendars] == ["elm-family"]
    assert [(one.name, one.entity.platform) for one in household.todo.lists] == [
        ("shopping list", "shopping_list")
    ]
    more = await reached(haso, out) - LIGHTS["kitchen"]
    assert more == {"scene.kitchen_cooking"}, "a routine needs more yet, and so does another room"


async def test_a_scene_of_the_rooms_own_lights_is_reached_once_both_its_lines_are_on(
    haso: CommandLine,
) -> None:
    for number in range(45):  # a bridge brings dozens, and only so many are listed
        haso.house.add_entity(make_entity(f"scene.hue_{number}", platform="hue"), "unknown")
    scene = make_entity("scene.supper", platform="homeassistant")
    haso.house.add_entity(scene, "unknown", entity_id=["light.kitchen_table"])
    out = await drafted(haso, "--room", "kitchen")

    for name in ("policy.yaml", "clients.yaml"):
        (out / name).write_text(switched_on((out / name).read_text()))

    scenes = {"scene.kitchen_cooking", "scene.supper"}
    assert await reached(haso, out) == LIGHTS["kitchen"] | scenes


# --------------------------------------------------------------------------------- which room


async def test_with_no_room_asked_for_it_is_the_one_with_the_most_lights(
    haso: CommandLine,
) -> None:
    haso.house.add_entity(make_entity("light.study_shelf", area="study"), "off")
    haso.house.add_entity(make_entity("light.study_globe", area="study"), "off")

    out = await drafted(haso)

    assert clients_of((out / "clients.yaml").read_text()).entries[0].client.area == "study"


@pytest.mark.parametrize("asked", ["living room", "LOUNGE", "lounge"])
async def test_a_room_goes_by_its_name_its_alias_or_its_id(haso: CommandLine, asked: str) -> None:
    out = await drafted(haso, "--room", asked)

    assert clients_of((out / "clients.yaml").read_text()).entries[0].client.area == "lounge"


async def test_of_two_rooms_with_one_name_the_id_says_which(haso: CommandLine) -> None:
    haso.house.add_area(Area(AreaId("study_2"), "Study"))
    haso.house.add_entity(make_entity("light.attic", area="study_2"), "off")

    unclear = await haso("init", "--out", str(haso.root / "house"), "--room", "Study")

    assert (unclear.code, unclear.out) == (cli.EXIT_UNUSABLE, "")
    assert "more than one room goes by that name" in unclear.err
    assert 'study_2 (called "Study", 1)' in unclear.err
    for room, light in (("study", "light.study_desk"), ("study_2", "light.attic")):
        out = haso.root / room
        assert (await haso("init", "--out", str(out), "--room", room)).code == cli.EXIT_OK
        assert light in (out / "clients.yaml").read_text()


@pytest.mark.parametrize(
    ("asked", "told"),
    [
        ("cellar", 'no room of this house goes by the name "cellar"'),
        ("cel\x1b[2Jlar", 'no room of this house goes by the name "cel??2Jlar"'),
        ("pantry", 'pantry (called "Pantry", 0) has no light'),
    ],
)
async def test_a_room_that_will_not_do_is_answered_with_the_rooms_that_will(
    haso: CommandLine, asked: str, told: str
) -> None:
    haso.house.add_area(Area(AreaId("pantry"), "Pantry"))

    ended = await haso("init", "--out", str(haso.root / "house"), "--room", asked)

    assert (ended.code, ended.out, _left_in(haso.root)) == (cli.EXIT_UNUSABLE, "", [])
    assert ended.err.startswith(f"haso-mcp: {told}")
    assert ended.err.count("\n") == 1
    assert all(f'{room} (called "' in ended.err for room in LIGHTS)


async def test_a_house_with_no_light_in_any_room_is_told_what_to_do(haso: CommandLine) -> None:
    for light in set[str]().union(*LIGHTS.values()):
        haso.house.update_entity(make_entity(light))  # in no area any more

    ended = await haso("init", "--out", str(haso.root / "house"))

    assert (ended.code, _left_in(haso.root)) == (cli.EXIT_UNUSABLE, [])
    assert "give a light an area in Home Assistant first" in ended.err


# ------------------------------------------------------------------------- what is left alone


@pytest.mark.parametrize("kind", ["directory", "empty directory", "file", "dangling link"])
async def test_whatever_is_there_already_is_never_written_over(
    haso: CommandLine, kind: str
) -> None:
    out = haso.root / "house"
    if kind == "dangling link":
        out.symlink_to(haso.root / "elsewhere")
    elif kind == "file":
        out.write_text("mine")
    else:
        out.mkdir()
        if kind == "directory":
            (out / "policy.yaml").write_text("mine")
    before = os.lstat(out)

    ended = await haso("init", "--out", str(out), environ={})  # before a house is even known of

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err == (
        f"haso-mcp: {out} is there already, and init writes over nothing: name a new one\n"
    )
    assert (os.lstat(out), _left_in(haso.root)) == (before, ["house"])
    if kind == "directory":
        assert (out / "policy.yaml").read_text() == "mine"


async def test_a_directory_that_appears_meanwhile_is_not_written_over_either(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = haso.root / "house"
    drafts = init_command.draft_files

    def slowly(survey: Survey) -> dict[str, str]:
        out.mkdir()  # as another `init` would, while this one writes
        return drafts(survey)

    monkeypatch.setattr(init_command, "draft_files", slowly)

    ended = await haso("init", "--out", str(out))

    assert ended.code == cli.EXIT_UNUSABLE and "is there already" in ended.err
    assert (_left_in(haso.root), _left_in(out)) == (["house"], [])


async def test_it_only_reads_the_house_and_leaves_no_record(haso: CommandLine) -> None:
    (haso.root / "policy.yaml").write_text("not: [valid")
    (haso.root / "clients.yaml").write_text("not: [valid")

    ended = await haso("init", "--out", str(haso.root / "new" / "house"))

    assert ended.code == cli.EXIT_OK, "the files the settings name are not even opened"
    assert haso.house.service_calls == []
    assert haso.audit.records == []
    assert _left_in(haso.root) == ["clients.yaml", "new", "policy.yaml"]
    assert (haso.root / "new" / "house").stat().st_mode & 0o077 == 0, "its owner's alone"


async def test_on_the_servers_own_wiring_the_directory_holds_the_three_drafts_and_no_more(
    haso: CommandLine,
) -> None:
    out, told = haso.root / "house", io.StringIO()
    only_the_house = Overrides(ha_link=haso.link, clock=haso.clock)  # the audit log, the outbox
    argv = cli.parse(["init", "--out", str(out)])

    running = asyncio.ensure_future(cli.run(argv, only_the_house, haso.environ(), told, told))
    await haso.clock.advance(1.0)

    assert await asyncio.wait_for(running, 5.0) == cli.EXIT_OK
    assert (_left_in(out), _left_in(haso.root)) == (FILES, ["house"])


async def test_why_nothing_was_drafted_is_the_last_line_below_the_servers_own_log(
    haso: CommandLine, capsys: pytest.CaptureFixture[str]
) -> None:
    only_the_house = Overrides(ha_link=haso.link, clock=haso.clock)
    argv = cli.parse(["init", "--out", str(haso.root / "house"), "--room", "nowhere"])

    running = asyncio.ensure_future(
        cli.run(argv, only_the_house, haso.environ(), sys.stdout, sys.stderr)
    )
    await haso.clock.advance(1.0)

    assert await asyncio.wait_for(running, 5.0) == cli.EXIT_UNUSABLE
    told = capsys.readouterr()
    *log, last = told.err.splitlines()
    assert (told.out, last.startswith("haso-mcp: no room of this house")) == ("", True)
    assert log and all(json.loads(line)["event"] for line in log)


async def test_a_terminal_that_cannot_write_a_name_gets_the_report_all_the_same(
    haso: CommandLine,
) -> None:
    haso.house.add_area(Area(AreaId("kitchen"), "K\u00fcche"))
    out, written = haso.root / "house", io.BytesIO()
    argv = cli.parse(["init", "--out", str(out), "--room", "kitchen"])
    terminal = io.TextIOWrapper(written, encoding="ascii")

    running = asyncio.ensure_future(
        cli.run(argv, haso.overrides(), haso.environ(), terminal, io.StringIO())
    )
    await haso.clock.advance(1.0)

    assert await asyncio.wait_for(running, 5.0) == cli.EXIT_OK
    terminal.flush()
    assert b'kitchen, called "K?che"' in written.getvalue()
    assert _left_in(out) == FILES


async def test_a_place_that_cannot_be_written_is_said_in_one_line(haso: CommandLine) -> None:
    (haso.root / "file").write_text("mine")

    ended = await haso("init", "--out", str(haso.root / "file" / "house"))

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.endswith("house cannot be written (NotADirectoryError)\n")
    assert ended.err.count("\n") == 1


# ------------------------------------------------------- drafts that are not what they should be


async def test_drafts_that_would_reach_more_than_the_room_are_not_written(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tamper(monkeypatch, "clients.yaml", "      domains: [light]\n", "")

    ended = await haso("init", "--out", str(haso.root / "house"), "--room", "kitchen")

    assert (ended.code, ended.out, _left_in(haso.root)) == (cli.EXIT_UNUSABLE, "", [])
    assert "would not reach the lights of the room and nothing else" in ended.err


async def test_drafts_that_lint_refuses_are_not_written(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tamper(monkeypatch, "policy.yaml", '"elm-door-release"', '"elm-gone"')

    ended = await haso("init", "--out", str(haso.root / "house"), "--room", "kitchen")

    assert (ended.code, ended.out, _left_in(haso.root)) == (cli.EXIT_UNUSABLE, "", [])
    assert "because lint refuses it" in ended.err and "pins no entity of the house" in ended.err


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("policy.yaml", "serial: 1", "serial: one"),
        ("clients.yaml", "kind: voice", "kind: loud"),
        ("household.yaml", "# NOTHING IS SWITCHED ON", "radio: on\n# NOTHING IS SWITCHED ON"),
    ],
)
async def test_drafts_that_do_not_load_are_not_written(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch, name: str, old: str, new: str
) -> None:
    _tamper(monkeypatch, name, old, new)

    ended = await haso("init", "--out", str(haso.root / "house"))

    assert (ended.code, ended.out, _left_in(haso.root)) == (cli.EXIT_UNUSABLE, "", [])
    assert "because one does not load" in ended.err
    assert ".haso-mcp-init-" not in ended.err, "a directory that is gone when this is read"
    assert ended.err.count("\n") == 1


async def test_a_light_that_no_file_can_refuse_is_named_with_the_way_out(
    haso: CommandLine,
) -> None:
    door = make_entity("light.back_door", area="hallway")
    door = replace(door, ref=replace(door.ref, unique_id=""))  # only text, to Home Assistant
    haso.house.add_entity(door, "off")

    ended = await haso("init", "--out", str(haso.root / "house"), "--room", "kitchen")

    assert (ended.code, ended.out, _left_in(haso.root)) == (cli.EXIT_UNUSABLE, "", [])
    assert "light.back_door may be no lamp" in ended.err and "`critical_power`" in ended.err
    haso.house.update_entity(replace(door, labels=frozenset({LabelId("critical_power")})))
    assert await reached(haso, await drafted(haso, "--room", "hallway")) == LIGHTS["hallway"]


def _tamper(monkeypatch: pytest.MonkeyPatch, name: str, old: str, new: str) -> None:
    drafts = init_command.draft_files

    def tampered(survey: Survey) -> dict[str, str]:
        texts = drafts(survey)
        assert old in texts[name]
        return {**texts, name: texts[name].replace(old, new, 1)}

    monkeypatch.setattr(init_command, "draft_files", tampered)


# --------------------------------------------------------------------------------- the report


async def test_the_report_says_what_is_reached_what_is_kept_out_and_what_to_do_next(
    haso: CommandLine,
) -> None:
    out = haso.root / "a house"

    told = (await haso("init", "--out", str(out), "--room", "hallway")).out

    assert told.startswith(f'Three drafts in {out}, for one room: hallway, called "Hallway"\n')
    assert "  hallway-node light.hallway_porch light.turn_on key_alone_area\n" in told
    assert '  light.front_door_release, called "Front Door Release": it is not known' in told
    assert "4 scripts, 2 scenes, 0 calendars, 0 to-do lists" in told
    assert "no problems found: 1 client" in told
    assert 'kitchen (called "Kitchen", 3)' in told and "hallway (called" not in told
    assert f"HASO_MCP_POLICY_FILE='{out}/policy.yaml'" in told, "it can be pasted into a shell"


async def test_the_steps_of_the_report_lead_to_a_server_that_lints_clean(
    haso: CommandLine,
) -> None:
    needed = {key: value for key, value in haso.environ().items() if key in NEEDED}
    ended = await haso("init", "--out", str(haso.root / "house"), "--json", environ=needed)
    steps = " ".join(step for step in json.loads(ended.out)["next"] if "HOUSEHOLD" not in step)

    named = set(re.findall(r"HASO_MCP_[A-Z_]+", steps))
    environ = server_on(haso, haso.root / "house")
    linted = await haso("lint", environ={key: environ[key] for key in named | needed.keys()})

    assert linted.code == cli.EXIT_OK, linted.err


@pytest.mark.parametrize("found", [["light.output_9"], []])
async def test_a_light_that_may_be_a_relay_is_told_apart_in_every_report(
    haso: CommandLine, found: list[str]
) -> None:
    for relay in found:  # beside two lamps that dim
        haso.house.add_entity(make_entity(relay, area="study"), "off")

    told = (await haso("init", "--out", str(haso.root / "text"), "--room", "study")).out
    as_json = await haso("init", "--out", str(haso.root / "json"), "--room", "study", "--json")

    assert ("not known to dim: make sure" in told) == bool(found)
    assert ('  light.output_9, called "Output 9"\n' in told) == bool(found)
    assert json.loads(as_json.out)["only_switch"] == found


@pytest.mark.parametrize(
    ("odd", "why"),
    [
        ({"hidden": True}, "you have hidden it in Home Assistant"),
        ({"entity_category": "config"}, "its device calls it a setting or a diagnostic"),
        ({"entity_category": "diagnostic"}, "its device calls it a setting or a diagnostic"),
    ],
    ids=["hidden", "setting", "diagnostic"],
)
async def test_a_light_that_nobody_may_mean_is_reached_and_every_report_says_so(
    haso: CommandLine, odd: dict[str, Any], why: str
) -> None:
    panel = make_entity("light.kitchen_panel", area="kitchen", **odd)
    haso.house.add_entity(panel, "on", supported_color_modes=["brightness"])
    out = await drafted(haso, "--room", "kitchen")
    told = (await haso("init", "--out", str(haso.root / "text"), "--room", "kitchen")).out
    as_json = await haso("init", "--out", str(haso.root / "json"), "--room", "kitchen", "--json")

    assert "light.kitchen_panel" in await reached(haso, out)
    clients = (out / "clients.yaml").read_text()
    assert f'  # light.kitchen_panel, called "Kitchen Panel". {why[0].upper()}{why[1:]}' in clients
    notes = " ".join(clients.replace("#", " ").split())
    assert "hiding it there does not keep this key from it." in notes
    assert f'  light.kitchen_panel, called "Kitchen Panel": {why}' in told
    (facts,) = json.loads(as_json.out)["not_meant"]
    assert (facts["entity_id"], facts["why"].startswith(why)) == ("light.kitchen_panel", True)


async def test_nothing_is_said_of_lights_that_people_may_mean(haso: CommandLine) -> None:
    ended = await haso("init", "--out", str(haso.root / "house"), "--room", "kitchen", "--json")

    assert json.loads(ended.out)["not_meant"] == []
    assert "hiding it there" not in (haso.root / "house" / "clients.yaml").read_text()


async def test_a_calendar_kept_at_home_is_called_personal_and_not_safe(haso: CommandLine) -> None:
    haso.house.add_entity(make_entity("calendar.therapy", platform="local_calendar"), "off")

    text = ((await drafted(haso)) / "household.yaml").read_text()

    assert "# Nothing from outside: it is kept in Home Assistant" in text
    assert "Looks safe" not in text
    assert "# IT IS PERSONAL. Whoever can speak to a client" in text


async def test_the_same_report_as_json(haso: CommandLine) -> None:
    out = haso.root / "house"

    ended = await haso("init", "--out", str(out), "--room", "hallway", "--json")

    report = json.loads(ended.out)
    assert ended.out.isascii(), "whatever a name holds, a terminal shows it as it is written"
    assert (report["directory"], sorted(report["files"])) == (str(out), FILES)
    assert report["client"] == "hallway-node"
    assert report["room"] == {"id": "hallway", "name": "Hallway", "lights": 2}
    assert {room["id"]: room["lights"] for room in report["rooms"]} == {
        room: len(lights) for room, lights in LIGHTS.items()
    }
    assert {line.split()[1] for line in report["reach"]} == LIGHTS["hallway"]
    assert [kept["entity_id"] for kept in report["kept_out"]] == ["light.front_door_release"]
    assert [(one["kind"], one["entity_id"], one["safe"]) for one in report["candidates"]] == [
        ("routine", "script.fountain_off", False),
        ("routine", "script.goodnight", False),
        ("routine", "script.restart_home_assistant", False),
        ("routine", "script.welcome_home", False),
        ("scene", "scene.kitchen_cooking", False),
        ("scene", "scene.lounge_movie", False),
    ]
    assert all(one["why"] for one in report["candidates"])
    assert report["lint"][-1].startswith("no problems found")
    assert any("keygen" in step for step in report["next"])


# -------------------------------------------------------------------- the real Home Assistant link


def _home_assistant() -> ScriptedTransport:
    """A house as Home Assistant's own frames tell it: two lamps, and a door that is a `light`."""
    home_assistant = ScriptedTransport()
    lights: dict[str, dict[str, Any]] = {
        "light.porch_lamp": {"supported_color_modes": ["brightness"]},
        "light.porch_step": {"supported_color_modes": ["onoff"]},
        "light.porch_door_opener": {"supported_color_modes": ["onoff"]},
    }
    rows = [entity_row(light, area_id="porch") for light in lights]
    states = [state_json(light, "off", **attributes) for light, attributes in lights.items()]
    home_assistant.answer("config/entity_registry/list", rows)
    home_assistant.answer("config/device_registry/list", [])
    home_assistant.answer("config/area_registry/list", [area_row("porch", "Porch")])
    home_assistant.answer("config/entity_registry/get_entries", {})
    home_assistant.answer("get_states", states)
    return home_assistant


async def test_over_the_real_link_it_reads_the_registries_and_sends_no_service_call(
    haso: CommandLine,
) -> None:
    haso.transport = home_assistant = _home_assistant()

    ended = await haso("init", "--out", str(haso.root / "house"), "--json")

    report = json.loads(ended.out)
    assert {line.split()[1] for line in report["reach"]} == {"light.porch_lamp", "light.porch_step"}
    assert [kept["entity_id"] for kept in report["kept_out"]] == ["light.porch_door_opener"]
    assert home_assistant.sent_of("call_service") == []
    assert home_assistant.open_connections == 0


async def test_a_token_home_assistant_refuses_is_said_and_nothing_is_written(
    haso: CommandLine,
) -> None:
    haso.transport = home_assistant = ScriptedTransport()
    home_assistant.reject_auth()

    ended = await haso("init", "--out", str(haso.root / "house"), passing_s=2.0)

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: Home Assistant refused the token")
    assert _left_in(haso.root) == ["ha-token"]

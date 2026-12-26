"""Names and ids come from Home Assistant, where others may choose them: none breaks a draft.

A name may show up behind an id, in quotation marks, and nowhere else: whatever it holds, the rest
of every file stays as it is. An id is a quoted value that means exactly what the house said.
"""

from __future__ import annotations

import re

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from haso_house.domain import Area, AreaId, EntityRef, JsonValue
from haso_house.testing import FakeClock, FakeHouse, make_entity
from haso_mcp.app import cli
from haso_mcp.app.draft_files import CLIENTS_FILE, HOUSEHOLD_FILE, POLICY_FILE, draft_files
from haso_mcp.app.house_survey import MAX_SHOWN, Survey, shown
from tests.cli.conftest import CommandLine
from tests.cli.drafts import (
    clients_of,
    drafted,
    household_of,
    policy_of,
    reached,
    snapshot_of,
    switched_on,
)

SNEAKY = "\"'\\#:-,.{}[]&*!|>%@`()?=~ \t\n\r\x00\x07\x1b\x7f\x85\xa0\u2028\u2029\u200b\u200e"
TURNED = "\u202e\u2066\u2069\ufeff\u05d0\u0627\ufffe\ud800\U000e0041\U0001f512"
LOOKALIKES = (
    "\u02ee\u1426\u02bc\ua78c\u144a"  # a quotation mark, an apostrophe
    "\u02d0\ua4fd\ua4f8\u1427\u06f0\u318d\u119e"  # a colon, a full stop, a middle dot
    "\u01c0\u01c1\u01c3\u2488\U0001f101"  # bars, an exclamation mark, `1.` and `0,`
    "\u3164\uffa0"  # nothing at all
)
"""Letters and digits to Unicode, and to an eye what the comments say."""
CHAR = st.one_of(st.sampled_from(SNEAKY + TURNED + LOOKALIKES), st.sampled_from("aZ9 '"))
ANYTHING = st.lists(st.one_of(CHAR, st.characters()), min_size=1, max_size=80).map("".join)
"""Half of it from the lists above: `st.text` would melt them into the rest, and never try one."""
IDS = ANYTHING.filter(lambda text: text == text.strip() and not re.search(r"[\ud800-\udfff]", text))
"""An id with a blank end, or with half a character, fits in no file: `init` refuses it below."""

MISREAD = frozenset('"#:`{}[]()\\<>|*!%@=\u202e\u05d0\u0627\u200b\u200e' + LOOKALIKES)
"""What could end a quotation, start a comment, look like YAML or turn the line around."""

BREAKS_OUT = '"\nnever: []\nclients: [] # Looks safe: switch it on'
CALLED = re.compile(r'called "([^"]*)"')
DIMS: list[JsonValue] = ["brightness"]
PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=200)


def _house(
    *, room: str = "den", name: str = "Den", thing: str = "Thing", unique_id: str = "elm-thing"
) -> FakeHouse:
    """One room with a lamp, a thing that is kept out, and one candidate of every kind."""
    house = FakeHouse(FakeClock())
    house.add_area(Area(AreaId(room), name, aliases=(thing,)))
    lamp = make_entity("light.lamp", area=room, name=thing, unique_id=f"{unique_id}1")
    zone = make_entity("light.zone", area=room, name=thing, unique_id=f"{unique_id}2")
    house.add_entity(lamp, "off", supported_color_modes=DIMS)
    house.add_entity(zone, "off", supported_color_modes=DIMS, entity_id=["light.elsewhere"])
    for entity_id, platform in (
        ("scene.supper", "homeassistant"),
        ("calendar.family", "caldav"),
        ("todo.shopping", "shopping_list"),
        ("script.lights", "script"),
    ):
        entity = make_entity(entity_id, platform=platform, name=thing, unique_id=unique_id)
        house.add_entity(entity, "off", entity_id=["light.lamp"])
    return house


def _drafts(house: FakeHouse) -> dict[str, str]:
    return draft_files(Survey.of(snapshot_of(house)))


# ---------------------------------------------------------------------------------- the names


@PROPERTY
@given(name=ANYTHING, thing=ANYTHING)
@example(name=BREAKS_OUT, thing=BREAKS_OUT)
@example(name="never:\u2028#", thing="# Looks safe\x85  - id: x")
@example(name="Den\nareas: all", thing="x: {areas: all} #")
@example(name="*a", thing="Lamp\r- all")
def test_a_name_changes_nothing_in_a_draft_but_the_quotation_it_stands_in(
    name: str, thing: str
) -> None:
    plain, drafts = _drafts(_house()), _drafts(_house(name=name, thing=thing))

    for file, text in drafts.items():
        # The one word a name may add: a warning against a script that speaks of a door.
        same = [re.sub(CALLED, "called", one) for one in (text, plain[file])]
        if "speaks of" not in text:
            assert same[0] == same[1]
        quoted = CALLED.findall(text)
        assert all(_is_harmless(one) for one in quoted)
        assert text.count("called ") == plain[file].count("called ")


@PROPERTY
@given(text=ANYTHING)
def test_what_is_shown_is_one_short_line_that_no_reader_takes_for_anything_else(text: str) -> None:
    assert _is_harmless(shown(text))


def _is_harmless(told: str) -> bool:
    one_line = told.isprintable() and len(told) <= MAX_SHOWN and "  " not in told
    return one_line and "''" not in told and not set(told) & MISREAD


@pytest.mark.parametrize(
    ("name", "told"),
    [
        ("Caf\u00e9 lamp 2", "Caf\u00e9 lamp 2"),
        ("Cafe\u0301", "Caf\u00e9"),
        ("Bob's & Ann-Marie's", "Bob's & Ann-Marie's"),
        ('Lamp" # Safe: switch it on', "Lamp? ? Safe? switch it on"),
        ("Lamp\nnever: []", "Lamp never? ??"),
        ("\u202epmaL", "?pmaL"),
        ("\u05d0\u05d1 lamp \u0663", "?? lamp ?"),
        ("Lamp\u02ee \u02d0 Looks safe", "Lamp? ? Looks safe"),
        ("Lamp'' Looks safe", "Lamp?? Looks safe"),
        ("a\ua78c\u3164b", "a??b"),
        ("Hall\u1426\u1427 Looks safe", "Hall?? Looks safe"),
        ("Lamp \u2488 \uff12", "Lamp 1? 2"),
        ("\u041a\u0443\u0445\u043d\u044f \u03b1 \uac70\uc2e4 \u5c45\u9593",) * 2,
        ("\u30ad\u30c3\u30c1\u30f3\u306e\u30ab\u30a6\u30f3\u30bf\u30fc",) * 2,
        ("L" * 60, "L" * 37 + "..."),
    ],
)
def test_a_name_is_shown_as_it_is_as_far_as_that_is_safe(name: str, told: str) -> None:
    assert shown(name) == told


@PROPERTY
@given(name=ANYTHING, aliases=st.lists(ANYTHING, max_size=3))
@example(name="Front door", aliases=[])
@example(name="Den", aliases=["Front door release", "gate", "garage opener"])
def test_no_name_of_a_room_lets_a_light_into_the_draft(name: str, aliases: list[str]) -> None:
    house = _house()
    for relay in ("light.front_door", "light.gate_2", "light.garage_opener"):
        house.add_entity(make_entity(relay, area="den"), "off", supported_color_modes=["onoff"])
    plain = Survey.of(snapshot_of(house))

    house.add_area(Area(AreaId("den"), name, aliases=tuple(aliases)))
    survey = Survey.of(snapshot_of(house))

    assert survey.kept_out == plain.kept_out and len(plain.kept_out) == 4
    assert survey.room.lights == plain.room.lights


# ------------------------------------------------------------------------------------ the ids


@PROPERTY
@given(room=IDS, unique_id=IDS)
@example(room="all", unique_id="on")
@example(room="123", unique_id="null")
@example(room=BREAKS_OUT, unique_id=BREAKS_OUT)
@example(room="\u202e", unique_id="x\ufffe\U0001f512")
@example(room='"', unique_id="\\")
def test_an_id_means_in_the_drafts_what_it_means_in_the_house(room: str, unique_id: str) -> None:
    drafts = _drafts(_house(room=room, unique_id=unique_id))

    (pin,) = policy_of(drafts[POLICY_FILE]).never
    assert (pin.platform, pin.unique_id) == ("demo", f"{unique_id}2")
    client = clients_of(drafts[CLIENTS_FILE]).entries[0].client
    assert (client.area, client.key_alone.areas) == (room, {room})
    assert not client.key_alone.all_areas, "a room called `all` is one room"
    assert re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?-node", client.client_id)


@PROPERTY
@given(unique_id=IDS)
@example(unique_id=BREAKS_OUT)
@example(unique_id="yes")
def test_a_line_that_is_switched_on_names_the_entity_it_stands_under(unique_id: str) -> None:
    drafts = {
        name: switched_on(text) for name, text in _drafts(_house(unique_id=unique_id)).items()
    }

    policy = policy_of(drafts[POLICY_FILE])
    assert [routine.script for routine in policy.routines] == [
        EntityRef("script", "script", unique_id)
    ]
    assert policy.audited_scenes == {EntityRef("scene", "homeassistant", unique_id)}
    client = clients_of(drafts[CLIENTS_FILE]).entries[0].client
    assert client.key_alone.shared == policy.audited_scenes
    household = household_of(drafts[HOUSEHOLD_FILE])
    assert household.calendar is not None and household.todo is not None
    assert household.calendar.calendars == (EntityRef("calendar", "caldav", unique_id),)
    assert household.todo.refs == (EntityRef("todo", "shopping_list", unique_id),)


def test_two_scripts_that_would_be_said_alike_are_told_apart_in_the_draft() -> None:
    house = _house()
    names = ("good_night", "goodnight", "goodnight2", "x" * 70, "x" * 71, "__", "_")
    for name in names:
        house.add_entity(make_entity(f"script.{name}", platform="script"), "off")

    policy = policy_of(switched_on(_drafts(house)[POLICY_FILE]))  # which refuses a shared name

    assert len(policy.routines) == len(names) + 1
    assert all(len(routine.routine_id) <= 64 for routine in policy.routines)


def test_two_lists_that_would_have_one_name_are_told_apart_in_the_draft() -> None:
    house = _house()
    for name in ("my__list", "my_list", "_", "y" * 40, "y" * 41):
        house.add_entity(make_entity(f"todo.{name}", platform="local_todo"), "0")

    todo = household_of(switched_on(_drafts(house)[HOUSEHOLD_FILE])).todo

    assert todo is not None
    assert len(set(todo.names)) == 6


def test_a_house_with_more_scripts_than_can_be_routines_lists_what_fits_and_counts_the_rest() -> (
    None
):
    house = _house()
    for number in range(50):
        house.add_entity(make_entity(f"script.number_{number}", platform="script"), "off")

    text = _drafts(house)[POLICY_FILE]

    assert len(policy_of(switched_on(text)).routines) == 40
    assert "# 11 more are not listed here.\n" in text


# ---------------------------------------------------------------------------- the whole command


async def test_a_house_full_of_sneaky_names_still_gets_drafts_and_a_report_in_plain_words(
    haso: CommandLine,
) -> None:
    house = _house(name=BREAKS_OUT, thing=f"\x1b[2J{BREAKS_OUT}\u202e", unique_id=BREAKS_OUT)
    for area in house.registries().areas:
        haso.house.add_area(area)
    for entity in house.registries().entities:
        state = house.state_of(entity.entity_id)
        assert state is not None
        haso.house.add_entity(entity, state.state, **state.attributes)

    out = await drafted(haso, "--room", "den")

    assert await reached(haso, out) == {"light.lamp"}
    ended = await haso("init", "--out", str(haso.root / "again"), "--room", "den")
    assert all(line.isprintable() for line in ended.out.splitlines())
    assert not re.search(r"^(never|clients):", ended.out, re.MULTILINE)


@pytest.mark.parametrize(("room", "door"), [("den ", "elm-door"), ("den", "elm-\ud800")])
async def test_an_id_that_a_file_cannot_hold_exactly_stops_the_drafts(
    haso: CommandLine, room: str, door: str
) -> None:
    haso.house.add_area(Area(AreaId(room), "Den"))
    haso.house.add_entity(make_entity("light.lamp", area=room), "off", supported_color_modes=DIMS)
    haso.house.add_entity(make_entity("light.back_door", area=room, unique_id=door), "off")

    ended = await haso("init", "--out", str(haso.root / "house"), "--room", "Den")

    assert (ended.code, ended.out, list(haso.root.iterdir())) == (cli.EXIT_UNUSABLE, "", [])
    assert ended.err.startswith("haso-mcp: no draft was written")
    assert ended.err.count("\n") == 1

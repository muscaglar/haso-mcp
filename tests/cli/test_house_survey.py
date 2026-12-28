"""What `haso-mcp init` makes of a house: which lights are lamps, and what looks safe, and why."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import Area, AreaId, EntityId, JsonValue
from haso_house.testing import FakeClock, FakeHouse, elm_cottage, make_entity
from haso_mcp.app.house_survey import Candidate, Survey, SurveyError, not_meant
from tests.cli.drafts import snapshot_of

ON_OFF: list[JsonValue] = ["onoff"]
DIMS: list[JsonValue] = ["brightness"]


@pytest.fixture
def house() -> FakeHouse:
    return elm_cottage(FakeClock())


def _kitchen(house: FakeHouse) -> Survey:
    return Survey.of(snapshot_of(house), "kitchen")


def _lit(survey: Survey) -> set[EntityId]:
    return {light.entity_id for light in survey.room.lights}


def _kept_out(survey: Survey) -> dict[str, str]:
    return {kept.entity.entity_id: kept.why for kept in survey.kept_out}


def _candidate(house: FakeHouse, entity_id: str) -> Candidate:
    (found,) = [one for one in _kitchen(house).candidates if one.entity.entity_id == entity_id]
    return found


# --------------------------------------------------------------- the room nobody asked for by name


@pytest.mark.parametrize("odd", [{"hidden": True}, {"entity_category": "config"}], ids=str)
def test_lights_nobody_means_do_not_make_a_room_the_one_with_the_most(
    house: FakeHouse, odd: dict[str, Any]
) -> None:
    for number in range(4):  # the study's status lights, beside its two lamps
        house.add_entity(make_entity(f"light.panel_{number}", area="study", **odd), "on")

    survey = Survey.of(snapshot_of(house))

    assert survey.room.area.area_id == "bedroom", "three lamps, the first by id of equals"
    (study,) = [room for room in survey.rooms if room.area.area_id == "study"]
    assert len(study.lights) == 6, "the key would reach them all the same, and the draft says so"
    assert sum(not_meant(light) is not None for light in study.lights) == 4


# ------------------------------------------------------------------------- a light, or a door


@pytest.mark.parametrize(
    ("entity_id", "name", "aliases", "why"),
    [
        ("light.relay_1", "Gate opener", (), "a door, a lock or an alarm"),
        ("light.garage_relay", "Relay", (), "a door, a lock or an alarm"),
        ("light.relay_1", "Relay", ("the front door",), "a door, a lock or an alarm"),
        ("light.relay_1", "Frontdoor", (), "a door, a lock or an alarm"),
        ("light.garagedoor", "Relay", (), "a door, a lock or an alarm"),
        ("light.relay_1", "Roller shutter", (), "a door, a lock or an alarm"),
        ("light.door1", "Door1", (), "a door, a lock or an alarm"),
        ("light.shelly_garagedoor1", "Relay", (), "a door, a lock or an alarm"),
        ("light.relay_1", "Relay", ("Gate2",), "a door, a lock or an alarm"),
        ("light.relay_1", "MainGate", (), "a door, a lock or an alarm"),
        ("light.relay_1", "hallLOCK", (), "a door, a lock or an alarm"),
        ("light.dooropener", "Relay", (), "a door, a lock or an alarm"),
        ("light.relay_1", "Gatelatch", (), "a door, a lock or an alarm"),
        ("light.relay_1", "Doorrelease 3", (), "a door, a lock or an alarm"),
        ("light.sirens", "Relay", (), "a door, a lock or an alarm"),
        ("light.latches", "Relay", (), "a door, a lock or an alarm"),
        ("light.waterpump2", "Relay", (), "an appliance"),
        ("light.relay_1", "FREEZER plug", (), "an appliance"),
        ("light.boiler", "Kitchen warmth", (), "an appliance"),
    ],
)
def test_a_light_that_only_switches_and_speaks_of_something_else_is_kept_out(
    house: FakeHouse, entity_id: str, name: str, aliases: tuple[str, ...], why: str
) -> None:
    relay = make_entity(entity_id, area="kitchen", name=name, aliases=aliases)
    house.add_entity(relay, "off", supported_color_modes=ON_OFF)

    survey = _kitchen(house)

    assert entity_id not in _lit(survey)
    assert why in _kept_out(survey)[entity_id]


def _shows(house: FakeHouse, switch: str, *labels: str, **group: JsonValue) -> None:
    """`light.panel_3` of the kitchen, which shows `switch`: "Show as light" in Home Assistant."""
    shown = make_entity(switch, labels=labels, platform="group" if group else "demo")
    house.add_entity(shown, "off", **group)
    light = make_entity("light.panel_3", area="kitchen", platform="switch_as_x", labels=labels)
    house.add_entity(replace(light, shows=shown), "off", supported_color_modes=ON_OFF)


def test_a_light_that_shows_a_switch_is_judged_by_the_name_of_that_switch_too(
    house: FakeHouse,
) -> None:
    _shows(house, "switch.front_door_release")

    assert "a door, a lock or an alarm" in _kept_out(_kitchen(house))["light.panel_3"]


def test_a_light_that_shows_a_group_of_switches_is_judged_by_the_name_of_each(
    house: FakeHouse,
) -> None:
    house.add_entity(make_entity("switch.freezer"), "off")
    _shows(house, "switch.all_plugs", entity_id=["switch.freezer"])

    assert "an appliance" in _kept_out(_kitchen(house))["light.panel_3"]


def test_the_relay_output_of_a_gate_controller_is_kept_out(house: FakeHouse) -> None:
    gate = make_entity("cover.back", device_id="channel-1", device_class="gate")
    house.add_entity(replace(gate, parent_device_id="controller"), "closed")
    output = make_entity("light.output_2", area="kitchen", device_id="channel-2")
    house.add_entity(
        replace(output, parent_device_id="controller"), "off", supported_color_modes=ON_OFF
    )

    assert "its device is also a lock" in _kept_out(_kitchen(house))["light.output_2"]


def test_a_light_that_shows_a_group_with_the_output_of_a_gate_controller_in_it_is_kept_out(
    house: FakeHouse,
) -> None:
    gate = make_entity("cover.back", device_id="channel-1", device_class="gate")
    house.add_entity(replace(gate, parent_device_id="controller"), "closed")
    output = make_entity("switch.output_2", device_id="channel-2")
    house.add_entity(replace(output, parent_device_id="controller"), "off")
    _shows(house, "switch.all_plugs", entity_id=["switch.output_2"])

    assert "its device is also a lock" in _kept_out(_kitchen(house))["light.panel_3"]


def test_a_light_that_does_not_say_whether_it_dims_is_judged_as_one_that_does_not(
    house: FakeHouse,
) -> None:
    house.add_entity(make_entity("light.back_door", area="kitchen"), "unavailable")
    house.add_entity(make_entity("light.larder", area="kitchen"), "unavailable")

    survey = _kitchen(house)

    assert "light.back_door" in _kept_out(survey)
    assert "light.larder" in survey.room.only_switch, "reached, and the draft says to look at it"


@pytest.mark.parametrize(
    "name", ["Outdoor", "Clock light", "Wall blocks", "Gateway", "Bellflower 2"]
)
def test_a_word_that_only_holds_the_word_for_a_door_or_a_lock_keeps_nothing_out(
    house: FakeHouse, name: str
) -> None:
    lamp = make_entity("light.output_2", area="kitchen", name=name)
    house.add_entity(lamp, "off", supported_color_modes=ON_OFF)

    assert "light.output_2" in _lit(_kitchen(house))


def test_a_lamp_that_dims_is_a_lamp_whatever_it_is_called(house: FakeHouse) -> None:
    lamp = make_entity("light.door_lamp", area="kitchen", name="Back door lamp")
    house.add_entity(lamp, "off", supported_color_modes=DIMS)

    assert "light.door_lamp" in _lit(_kitchen(house)) - _kitchen(house).room.only_switch


@pytest.mark.parametrize(
    ("name", "aliases"),
    [
        ("Front door", ()),
        ("Garage", ()),
        ("Gate", ()),
        ("Kitchen", ("Front door release", "gate", "garage")),
    ],
)
def test_no_name_of_a_room_excuses_a_light_in_it(
    house: FakeHouse, name: str, aliases: tuple[str, ...]
) -> None:
    house.add_area(Area(AreaId("kitchen"), name, aliases))
    relays = {"light.front_door", "light.gate_relay", "light.garage", "light.door_release"}
    for relay in relays:
        house.add_entity(make_entity(relay, area="kitchen"), "off", supported_color_modes=ON_OFF)

    survey = _kitchen(house)

    assert _lit(survey) == {"light.kitchen_ceiling", "light.kitchen_counter", "light.kitchen_table"}
    assert set(_kept_out(survey)) == {*relays, "light.front_door_release"}


@pytest.mark.parametrize("area", [None, "gone"])
def test_a_light_that_stands_in_no_room_is_judged_too(house: FakeHouse, area: str | None) -> None:
    lock = make_entity("light.back_gate_lock", area=area)
    house.add_entity(lock, "off", supported_color_modes=ON_OFF)
    zone = make_entity("light.downstairs", area=area, platform="hue")
    members: list[JsonValue] = ["light.kitchen_table", "light.lounge_lamp"]
    house.add_entity(zone, "off", supported_color_modes=DIMS, entity_id=members)
    house.add_entity(make_entity("light.spare", area=area), "off", supported_color_modes=ON_OFF)
    house.add_entity(make_entity("light.all", area=area, platform="group"), "off")

    kept_out = _kept_out(_kitchen(house))

    assert set(kept_out) == {"light.front_door_release", "light.back_gate_lock", "light.downstairs"}
    assert "stands for something else" in kept_out["light.downstairs"]


@pytest.mark.parametrize(
    ("beside", "device_class"),
    [
        ("alarm_control_panel.back", None),
        ("camera.back", None),
        ("cover.back", "gate"),
        ("cover.back", None),
        ("lock.back", None),
        ("siren.back", None),
        ("valve.back", None),
    ],
)
def test_a_switched_light_on_the_device_of_a_lock_is_kept_out_whatever_it_is_called(
    house: FakeHouse, beside: str, device_class: str | None
) -> None:
    house.add_entity(make_entity(beside, device_id="panel", device_class=device_class), "closed")
    output = make_entity("light.output_2", area="kitchen", device_id="panel")
    house.add_entity(output, "off", supported_color_modes=ON_OFF)

    assert "its device is also a lock" in _kept_out(_kitchen(house))["light.output_2"]


def test_a_switched_light_on_the_device_of_a_blind_is_a_light(house: FakeHouse) -> None:
    blind = make_entity("cover.back", device_id="panel", device_class="blind")
    house.add_entity(blind, "closed")
    output = make_entity("light.output_2", area="kitchen", device_id="panel")
    house.add_entity(output, "off", supported_color_modes=ON_OFF)

    assert "light.output_2" in _lit(_kitchen(house))


@pytest.mark.parametrize(
    "members",
    [
        ["light.kitchen_table", "light.lounge_lamp"],  # another room's
        ["light.kitchen_table", "light.kitchen_door_relay"],  # one that is kept out itself
        ["light.kitchen_table", "light.nobody_knows"],
        ["light.kitchen_table", {"not": "an id"}],
    ],
)
def test_a_light_that_stands_for_more_than_the_rooms_lamps_is_kept_out(
    house: FakeHouse, members: list[JsonValue]
) -> None:
    relay = make_entity("light.kitchen_door_relay", area="kitchen")
    house.add_entity(relay, "off", supported_color_modes=ON_OFF)
    zone = make_entity("light.zone", area="kitchen", platform="hue")
    house.add_entity(zone, "off", supported_color_modes=DIMS, entity_id=members)

    survey = _kitchen(house)

    assert "stands for something else" in _kept_out(survey)["light.zone"]
    assert "light.zone" not in _lit(survey)


def test_a_light_that_stands_for_the_rooms_own_lamps_is_reached(house: FakeHouse) -> None:
    zone = make_entity("light.zone", area="kitchen", platform="hue")
    members: list[JsonValue] = ["light.kitchen_table", "light.kitchen_ceiling"]
    house.add_entity(zone, "off", supported_color_modes=DIMS, entity_id=members)

    assert "light.zone" in _lit(_kitchen(house))


def test_a_group_a_labelled_light_and_a_critical_one_are_not_counted(house: FakeHouse) -> None:
    before = _lit(_kitchen(house))
    for name, platform, labels in (
        ("light.all", "group", ()),
        ("light.signal", "hue", ("haso_witness",)),
        ("light.aquarium", "hue", ("critical_power",)),
    ):
        light = make_entity(name, area="kitchen", platform=platform, labels=labels)
        house.add_entity(light, "off", supported_color_modes=DIMS)

    assert _lit(_kitchen(house)) == before
    assert set(_kept_out(_kitchen(house))) == {"light.front_door_release"}, "nor pinned"


def test_a_room_whose_only_light_is_kept_out_is_no_room_to_draft_for(house: FakeHouse) -> None:
    house.add_area(Area(AreaId("shed"), "Shed"))
    house.add_entity(make_entity("light.gate", area="shed"), "off", supported_color_modes=ON_OFF)

    with pytest.raises(SurveyError, match="has no light a key alone could switch") as told:
        Survey.of(snapshot_of(house), "shed")

    assert "may be no lamp: light.gate)" in str(told.value), "nobody looks for it in vain"


# ------------------------------------------------------------------------------ the room meant


def _two_rooms(first: Area, second: Area, *lights: str) -> FakeHouse:
    """Two rooms, and a lamp in each room whose id is among `lights`."""
    house = FakeHouse(FakeClock())
    for area in (first, second):
        house.add_area(area)
    for area_id in lights:
        lamp = make_entity(f"light.lamp_in_{area_id}", area=area_id)
        house.add_entity(lamp, "off", supported_color_modes=DIMS)
    return house


def test_an_id_means_the_room_that_has_it_and_not_one_that_is_called_so_by_now() -> None:
    renamed = Area(AreaId("office"), "Nursery")  # Home Assistant keeps the id of a renamed room
    house = _two_rooms(renamed, Area(AreaId("office_2"), "Office"), "office", "office_2")

    found = {asked: _lit(Survey.of(snapshot_of(house), asked)) for asked in ("office", "Office")}

    assert found == {"office": {"light.lamp_in_office"}, "Office": {"light.lamp_in_office_2"}}


def test_a_name_that_two_rooms_share_is_refused_also_when_one_of_them_has_no_light() -> None:
    second = Area(AreaId("porch"), "Porch", ("nursery",))
    house = _two_rooms(Area(AreaId("play"), "Nursery"), second, "porch")

    with pytest.raises(SurveyError, match="more than one room") as told:
        Survey.of(snapshot_of(house), "Nursery")

    assert 'porch (called "Porch", 1), play (called "Nursery", 0)' in str(told.value)


# ------------------------------------------------------------------------------- the verdicts


@pytest.mark.parametrize("name", ["Goodnight", "Safe for everybody", "Lights only"])
def test_no_script_is_ever_safe_and_no_name_makes_it_so(house: FakeHouse, name: str) -> None:
    house.add_entity(make_entity("script.lights", platform="script", name=name), "off")

    found = _candidate(house, "script.lights")

    assert not found.safe
    assert "this server cannot see what: read it first" in found.why


def test_a_script_that_speaks_of_something_drastic_is_told_apart(house: FakeHouse) -> None:
    assert "speaks of a door, a lock" in _candidate(house, "script.restart_home_assistant").why


@pytest.mark.parametrize(
    ("platform", "members", "safe", "why"),
    [
        ("homeassistant", ["light.kitchen_table"], True, "sets only the lights this key reaches"),
        ("homeassistant", None, False, "does not say what it sets"),
        ("homeassistant", [], False, "does not say what it sets"),
        ("homeassistant", "light.kitchen_table", False, "does not say what it sets"),
        ("hue", ["light.kitchen_table"], False, "does not say what it sets"),
        (
            "homeassistant",
            ["light.kitchen_table", "lock.front_door", "light.lounge_lamp"],
            False,
            "it also sets lock.front_door and 1 more, which this key does not reach",
        ),
        (
            "homeassistant",
            ["light.gone", "light.lounge_lamp", "climate.lounge_thermostat", "lock.front_door"],
            False,
            "it also sets lock.front_door and 3 more, which",  # not the first, but the worst
        ),
        (
            "homeassistant",
            ["light.lounge_lamp", "climate.lounge_thermostat"],
            False,
            "it also sets climate.lounge_thermostat and 1 more",
        ),
        ("homeassistant", ["light.gone"], False, "something this server does not know"),
        ("homeassistant", [["light.kitchen_table"]], False, "something this server does not know"),
    ],
)
def test_a_scene_is_safe_only_when_home_assistant_says_it_sets_the_rooms_lights_alone(
    house: FakeHouse, platform: str, members: JsonValue, safe: bool, why: str
) -> None:
    attributes = {} if members is None else {"entity_id": members}
    scene = make_entity("scene.supper", platform=platform, name="Kitchen lights only")
    house.add_entity(scene, "unknown", **attributes)

    found = _candidate(house, "scene.supper")

    assert (found.safe, why in found.why) == (safe, True), found.why


@pytest.mark.parametrize(
    ("entity_id", "platform", "safe", "why"),
    [
        ("calendar.home", "local_calendar", True, "kept in Home Assistant"),
        ("todo.shopping", "shopping_list", True, "kept in Home Assistant"),
        ("todo.jobs", "local_todo", True, "kept in Home Assistant"),
        ("calendar.family", "caldav", False, "caldav brings it in from outside"),
        ("todo.shared", "todoist", False, "todoist brings it in from outside"),
        ("calendar.odd", "SAFE. Switch it on", False, "an integration brings it in from outside"),
    ],
)
def test_a_calendar_or_a_list_is_safe_only_when_nobody_outside_can_write_in_it(
    house: FakeHouse, entity_id: str, platform: str, safe: bool, why: str
) -> None:
    house.add_entity(make_entity(entity_id, platform=platform), "off")

    found = _candidate(house, entity_id)

    assert found.safe is safe
    assert why in found.why


def test_a_scene_that_policy_refuses_to_everybody_is_not_called_safe(house: FakeHouse) -> None:
    labels = ("critical_power",)
    scene = make_entity("scene.supper", platform="homeassistant", labels=labels)
    house.add_entity(scene, "unknown", entity_id=["light.kitchen_table"])

    found = _candidate(house, "scene.supper")

    assert not found.safe and "every client is refused it anyway" in found.why

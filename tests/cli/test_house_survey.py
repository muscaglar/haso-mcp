"""What `haso-mcp init` makes of a house: which lights are lamps, and what looks safe, and why."""

from __future__ import annotations

import pytest

from haso_house.domain import Area, AreaId, EntityId, JsonValue
from haso_house.testing import FakeClock, FakeHouse, elm_cottage, make_entity
from haso_mcp.app.house_survey import Candidate, Survey, SurveyError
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


def test_a_light_that_does_not_say_whether_it_dims_is_judged_as_one_that_does_not(
    house: FakeHouse,
) -> None:
    house.add_entity(make_entity("light.back_door", area="kitchen"), "unavailable")
    house.add_entity(make_entity("light.larder", area="kitchen"), "unavailable")

    survey = _kitchen(house)

    assert "light.back_door" in _kept_out(survey)
    assert "light.larder" in survey.room.only_switch, "reached, and the draft says to look at it"


@pytest.mark.parametrize("name", ["Outdoor", "Clock light", "Wall blocks"])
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


def test_the_rooms_own_name_says_nothing_about_a_light_in_it() -> None:
    house = FakeHouse(FakeClock())
    house.add_area(Area(AreaId("garage"), "Garage"))
    for name in ("light.garage_strip", "light.garage_opener"):
        house.add_entity(make_entity(name, area="garage"), "off", supported_color_modes=ON_OFF)

    survey = Survey.of(snapshot_of(house))

    assert _lit(survey) == {"light.garage_strip"}
    assert set(_kept_out(survey)) == {"light.garage_opener"}


@pytest.mark.parametrize(
    ("beside", "device_class"),
    [("lock.back", None), ("camera.back", None), ("cover.back", "gate"), ("cover.back", None)],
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

    with pytest.raises(SurveyError, match="that room has no light a key alone could switch"):
        Survey.of(snapshot_of(house), "shed")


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

"""Elm Cottage: the fictional house every test, example and document uses.

Five rooms (hallway, kitchen, lounge, study, bedroom), thirteen ordinary lights (enough to cross
the 6 and 12 entity limits), and at least one entity for every tier and every NEVER rule. One
"light" is not a light at all: the intercom's door release, which its integration exposes as one.
No built-in rule can know that, so policy.yaml pins it by domain, platform and unique id, and it
sits in an ACTUATABLE domain on purpose: take the pin away and `light.turn_on` would open the
door, which is exactly what the fail-closed tests need to be able to show. Nothing here resembles
a real home. `Elm` names the entity ids tests reach for most.
"""

from __future__ import annotations

from haso_house.domain.actions import ActionKind
from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.clients import Client
from haso_house.domain.entities import Area, EntityRef
from haso_house.domain.ids import AreaId, EntityId, HaConnectionId, RoutineId
from haso_house.domain.never import NeverRule
from haso_house.domain.policy_rules import NumericClamp, PolicyDocument, Routine
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.clock import Clock
from haso_house.testing.builders import (
    automation_client,
    client_entry,
    clients_document,
    make_entity,
    operator_client,
    voice_client,
)
from haso_house.testing.fake_house import FakeHouse

KITCHEN_NODE_KEY = "elm-kitchen-node-test-key"
KITCHEN_NODE_NEXT_KEY = "elm-kitchen-node-next-test-key"
LOUNGE_NODE_KEY = "elm-lounge-node-test-key"
LAPTOP_KEY = "elm-laptop-test-key"
AUTOMATIONS_KEY = "elm-house-automations-test-key"
RETIRED_NODE_KEY = "elm-retired-node-test-key"

KITCHEN_BUTTON = EntityRef("binary_sensor", "esphome", "elm-kitchen-confirm")
LOUNGE_BUTTON = EntityRef("binary_sensor", "esphome", "elm-lounge-confirm")
KITCHEN_SPEAKER = EntityRef("media_player", "demo", "elm-kitchen-speaker")
HALLWAY_CEILING = EntityRef("light", "hue", "elm-hallway-ceiling")
DOOR_RELEASE = EntityRef("light", "intercom", "elm-door-release")
GOODNIGHT_SCRIPT = EntityRef("script", "script", "elm-goodnight")
WELCOME_SCRIPT = EntityRef("script", "script", "elm-welcome-home")
KITCHEN_COOKING_SCENE = EntityRef("scene", "homeassistant", "elm-kitchen-cooking")
LOUNGE_MOVIE_SCENE = EntityRef("scene", "homeassistant", "elm-lounge-movie")
KITCHEN_SPEAKER_DEVICE = "device-kitchen-speaker"


class Elm:
    """Entity ids tests reach for most, by short name: `Elm.kitchen_ceiling`, `Elm.front_door`."""

    kitchen_ceiling = EntityId("light.kitchen_ceiling")
    lounge_lamp = EntityId("light.lounge_lamp")
    hallway_ceiling = EntityId("light.hallway_ceiling")
    kitchen_speaker = EntityId("media_player.kitchen_speaker")
    lounge_thermostat = EntityId("climate.lounge_thermostat")
    lounge_blind = EntityId("cover.lounge_blind")
    garage_door = EntityId("cover.garage_door")
    front_door = EntityId("lock.front_door")
    server_rack = EntityId("switch.server_rack")
    door_release = EntityId("light.front_door_release")
    kitchen_button = EntityId("binary_sensor.kitchen_confirm_button")
    kitchen_temperature = EntityId("sensor.kitchen_temperature")
    goodnight = EntityId("script.goodnight")


_AREAS = (
    Area(AreaId("hallway"), "Hallway"),
    Area(AreaId("kitchen"), "Kitchen"),
    Area(AreaId("lounge"), "Lounge", aliases=("living room",)),
    Area(AreaId("study"), "Study"),
    Area(AreaId("bedroom"), "Bedroom"),
)

_LIGHTS = {
    "hallway": ("ceiling", "porch"),
    "kitchen": ("ceiling", "counter", "table"),
    "lounge": ("ceiling", "lamp", "shelf"),
    "study": ("ceiling", "desk"),
    "bedroom": ("ceiling", "lamp", "wardrobe"),
}

_MEDIA_PLAY_PAUSE_VOLUME = 1 | 4 | 16384
_COVER_OPEN_CLOSE_POSITION = 1 | 2 | 4
_CLIMATE_TARGET_TEMPERATURE = 1


def elm_cottage(clock: Clock) -> FakeHouse:
    """Build the furnished house. Everything is off, closed, idle or locked to begin with."""
    house = FakeHouse(clock)
    for area in _AREAS:
        house.add_area(area)
    for room, names in _LIGHTS.items():
        for name in names:
            house.add_entity(make_entity(f"light.{room}_{name}", area=room, platform="hue"))
    _add_comfort(house)
    _add_never_and_witness(house)
    return house


def _add_comfort(house: FakeHouse) -> None:
    add = house.add_entity
    add(make_entity("scene.kitchen_cooking", area="kitchen", platform="homeassistant"), "unknown")
    add(make_entity("scene.lounge_movie", area="lounge", platform="homeassistant"), "unknown")
    add(make_entity("script.goodnight", platform="script", unique_id=GOODNIGHT_SCRIPT.unique_id))
    add(make_entity("script.welcome_home", platform="script", unique_id=WELCOME_SCRIPT.unique_id))
    add(
        make_entity(
            "media_player.kitchen_speaker",
            area="kitchen",
            supported_features=_MEDIA_PLAY_PAUSE_VOLUME,
            device_id=KITCHEN_SPEAKER_DEVICE,
        ),
        "idle",
        volume_level=0.3,
    )
    add(
        make_entity("media_player.lounge_tv", area="lounge", device_class="tv"),
        "off",
    )
    for room in ("lounge", "bedroom"):
        add(
            make_entity(
                f"climate.{room}_thermostat",
                area=room,
                supported_features=_CLIMATE_TARGET_TEMPERATURE,
            ),
            "heat",
            temperature=19.0,
            current_temperature=18.5,
        )
    add(
        make_entity("sensor.kitchen_temperature", area="kitchen", device_class="temperature"),
        "20.5",
    )
    add(make_entity("sensor.outdoor_temperature", device_class="temperature"), "7.0")
    add(make_entity("vacuum.downstairs", area="hallway"), "docked")


def _add_never_and_witness(house: FakeHouse) -> None:
    add = house.add_entity
    blind = _COVER_OPEN_CLOSE_POSITION
    add(
        make_entity(
            "cover.lounge_blind", area="lounge", device_class="blind", supported_features=blind
        ),
        "closed",
        current_position=0,
    )
    add(make_entity("cover.garage_door", device_class="garage", platform="esphome"), "closed")
    add(make_entity("cover.study_hatch", area="study"), "closed")
    add(make_entity("lock.front_door", area="hallway", platform="zha"), "locked")
    add(make_entity("alarm_control_panel.house", area="hallway"), "disarmed")
    add(make_entity("camera.driveway"), "idle")
    add(make_entity("device_tracker.resident_phone"), "home")
    add(make_entity("person.resident"), "home")
    add(make_entity("siren.hallway", area="hallway"), "off")
    add(make_entity("valve.garden_tap"), "closed")
    add(make_entity("automation.morning_lights"), "on")
    add(make_entity("update.home_assistant_core"), "off")
    add(make_entity("switch.server_rack", area="study", labels=("critical_power",)), "on")
    add(make_entity("button.doorbell_chime", area="hallway"), "unknown")
    add(
        make_entity(
            "light.front_door_release",
            area="hallway",
            platform=DOOR_RELEASE.platform,
            unique_id=DOOR_RELEASE.unique_id,
        ),
        "off",
    )
    for room, ref in (("kitchen", KITCHEN_BUTTON), ("lounge", LOUNGE_BUTTON)):
        add(
            make_entity(
                f"binary_sensor.{room}_confirm_button",
                area=room,
                platform=ref.platform,
                unique_id=ref.unique_id,
            ),
            "off",
        )


def elm_snapshot(clock: Clock, generation: int = 1) -> HouseSnapshot:
    """The furnished house as a snapshot, for tests of anything that is a pure function of one."""
    house = elm_cottage(clock)
    registries = house.registries()
    return HouseSnapshot.build(
        entities=registries.entities,
        areas=registries.areas,
        states=house.states(),
        synced_at=clock.now(),
        connection_id=HaConnectionId("fake-connection-1"),
        generation=generation,
    )


def kitchen_node() -> Client:
    """The kitchen's voice node: own room, the shared hallway light, a pinned confirm button.

    Its anchor is the kitchen speaker, whose device gives area-less sentences the kitchen.
    """
    return voice_client(
        "kitchen-node",
        area="kitchen",
        shared=(HALLWAY_CEILING,),
        witness_areas=("lounge", "hallway"),
        witness_labels=("haso_witness",),
        witness_pin=KITCHEN_BUTTON,
        anchor=KITCHEN_SPEAKER,
    )


def lounge_node() -> Client:
    """The lounge's voice node. It has NO witness pin, so it can never satisfy the WITNESS tier.

    It has no anchor either, so a sentence that names no area misses the fast path for it.
    """
    return voice_client("lounge-node", area="lounge")


def elm_clients() -> ClientsDocument:
    """The clients.yaml of Elm Cottage, with the hashes of the `*_KEY` test keys above.

    The kitchen node is mid-rotation (two keys); `retired-node` is suspended.
    """
    return clients_document(
        client_entry(kitchen_node(), KITCHEN_NODE_KEY, KITCHEN_NODE_NEXT_KEY),
        client_entry(lounge_node(), LOUNGE_NODE_KEY),
        client_entry(operator_client("laptop"), LAPTOP_KEY),
        client_entry(automation_client("house-automations"), AUTOMATIONS_KEY),
        client_entry(voice_client("retired-node", area="study", suspended=True), RETIRED_NODE_KEY),
        serial=3,
    )


def elm_policy() -> PolicyDocument:
    """The policy.yaml of Elm Cottage: one extra NEVER pin, two clamps, two routines."""
    return PolicyDocument(
        serial=7,
        never=(
            NeverRule(
                "elm.door_release",
                domain=DOOR_RELEASE.domain,
                platform=DOOR_RELEASE.platform,
                unique_id=DOOR_RELEASE.unique_id,
            ),
        ),
        clamps=(
            NumericClamp(
                "elm.heating", ActionKind.SET_TEMPERATURE, 16.0, 21.0, stated_maximum=23.0
            ),
            NumericClamp("elm.volume", ActionKind.SET_VOLUME, 0.0, 40.0, stated_maximum=60.0),
        ),
        routines=(
            Routine(RoutineId("goodnight"), GOODNIGHT_SCRIPT, "Good night.", key_alone=True),
            Routine(RoutineId("welcome_home"), WELCOME_SCRIPT, "Welcome home."),
        ),
        audited_scenes=frozenset({KITCHEN_COOKING_SCENE, LOUNGE_MOVIE_SCENE}),
    )

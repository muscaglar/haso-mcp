"""Elm Cottage: the fictional house every test, example and document uses.

Five rooms, thirteen ordinary lights (enough to cross the 6 and 12 entity limits) and at least one
entity for every tier and every NEVER rule. The intercom's door release is a `light` on purpose:
only the policy pin stops `light.turn_on` opening the door, which the fail-closed tests rely on.
Both voice nodes speak what the text helper `input_text.house_notice` is set to.

A real device is never one entity. The kitchen counter light is a plug shown as a light, so it
has a `switch` twin of the SAME name, a power sensor, a status sensor, a firmware `update` and a
restart `button`; the lounge lamp has a sensor and an `update` too. No action can touch any of
them, so they widen no reach: they are there for "the kitchen" to mean what it means at home.

Its lights are lit as real ones are (`supported_color_modes`): colour lamps that also change their
white, whites that only warm or cool, plain dimmers, a colour strip with no white of its own
(the lounge shelf), and lights that only switch (the kitchen counter, the porch, the wardrobe).
Its speakers differ as real ones do (`supported_features`): the kitchen's can mute; the lounge's
takes a volume and cannot mute, like an AirPlay speaker on Home Assistant's Apple TV integration,
so a mute of it is a volume of 0.
"""

from __future__ import annotations

from haso_house.domain import (
    AnnounceSource,
    Area,
    AreaId,
    ClampKind,
    Client,
    ClientsDocument,
    EntityId,
    EntityRef,
    HaConnectionId,
    HouseSnapshot,
    JsonValue,
    NeverRule,
    NumericClamp,
    PolicyDocument,
    Routine,
    RoutineId,
    RoutineLength,
    SpokenConfig,
    SpokenLanguage,
)
from haso_house.ports import Clock
from haso_house.testing.builders import (
    client_entry,
    clients_document,
    make_entity,
    operator_client,
    voice_client,
)
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.location import ELM_LOCATION, add_location
from haso_house.testing.weather import ELM_WEATHER, WEATHER_ENTITY, add_weather

KITCHEN_NODE_KEY = "elm-kitchen-node-test-key"
KITCHEN_NODE_NEXT_KEY = "elm-kitchen-node-next-test-key"
LOUNGE_NODE_KEY = "elm-lounge-node-test-key"
LAPTOP_KEY = "elm-laptop-test-key"
RETIRED_NODE_KEY = "elm-retired-node-test-key"

KITCHEN_BUTTON = EntityRef("binary_sensor", "esphome", "elm-kitchen-confirm")
LOUNGE_BUTTON = EntityRef("binary_sensor", "esphome", "elm-lounge-confirm")
KITCHEN_SPEAKER = EntityRef("media_player", "demo", "elm-kitchen-speaker")
HALLWAY_CEILING = EntityRef("light", "hue", "elm-hallway-ceiling")
DOOR_RELEASE = EntityRef("light", "intercom", "elm-door-release")
GOODNIGHT_SCRIPT = EntityRef("script", "script", "elm-goodnight")
WELCOME_SCRIPT = EntityRef("script", "script", "elm-welcome-home")
RESTART_SCRIPT = EntityRef("script", "script", "elm-restart-home-assistant")
RESTART_QUESTION = "Restart Home Assistant? The house will be offline for a minute or two."
"""What the routine `restart_home_assistant` asks before every run: its `ask`."""
FOUNTAIN_SCRIPT = EntityRef("script", "script", "elm-fountain-off")
FOUNTAIN_ABOUT = "the garden fountain off for the minutes given, or with none until the morning"
KITCHEN_COOKING_SCENE = EntityRef("scene", "homeassistant", "elm-kitchen-cooking")
LOUNGE_MOVIE_SCENE = EntityRef("scene", "homeassistant", "elm-lounge-movie")
HOUSE_NOTICE = EntityRef("input_text", "input_text", "elm-house-notice")
KITCHEN_SPEAKER_DEVICE = "device-kitchen-speaker"
KITCHEN_COUNTER_PLUG_DEVICE = "device-kitchen-counter-plug"


class Elm:
    """Entity ids tests reach for most, by short name: `Elm.kitchen_ceiling`, `Elm.front_door`."""

    kitchen_ceiling = EntityId("light.kitchen_ceiling")
    kitchen_counter = EntityId("light.kitchen_counter")
    kitchen_counter_plug = EntityId("switch.kitchen_counter")
    kitchen_counter_firmware = EntityId("update.kitchen_counter_firmware")
    lounge_lamp = EntityId("light.lounge_lamp")
    hallway_ceiling = EntityId("light.hallway_ceiling")
    kitchen_speaker = EntityId("media_player.kitchen_speaker")
    lounge_speaker = EntityId("media_player.lounge_speaker")
    lounge_thermostat = EntityId("climate.lounge_thermostat")
    lounge_blind = EntityId("cover.lounge_blind")
    garage_door = EntityId("cover.garage_door")
    front_door = EntityId("lock.front_door")
    server_rack = EntityId("switch.server_rack")
    door_release = EntityId("light.front_door_release")
    kitchen_button = EntityId("binary_sensor.kitchen_confirm_button")
    kitchen_temperature = EntityId("sensor.kitchen_temperature")
    goodnight = EntityId("script.goodnight")
    restart_home_assistant = EntityId("script.restart_home_assistant")
    fountain_off = EntityId("script.fountain_off")
    house_notice = EntityId("input_text.house_notice")
    weather = WEATHER_ENTITY


_AREAS = (
    Area(AreaId("hallway"), "Hallway"),
    Area(AreaId("kitchen"), "Kitchen"),
    Area(AreaId("lounge"), "Lounge", aliases=("living room",)),
    Area(AreaId("study"), "Study"),
    Area(AreaId("bedroom"), "Bedroom"),
)

COLOR_AND_WHITE = ("color_temp", "xy")
WHITE = ("color_temp",)
DIMMER = ("brightness",)
COLOR_ONLY = ("hs",)
ON_OFF = ("onoff",)

_LIGHTS: dict[str, dict[str, tuple[str, ...]]] = {
    "hallway": {"ceiling": WHITE, "porch": ON_OFF},
    "kitchen": {"ceiling": WHITE, "counter": ON_OFF, "table": COLOR_AND_WHITE},
    "lounge": {"ceiling": DIMMER, "lamp": COLOR_AND_WHITE, "shelf": COLOR_ONLY},
    "study": {"ceiling": DIMMER, "desk": WHITE},
    "bedroom": {"ceiling": WHITE, "lamp": COLOR_AND_WHITE, "wardrobe": ON_OFF},
}
"""Each room's lights, and the colour modes each is lit in, as Home Assistant reports them."""

_MEDIA_PLAY_PAUSE_VOLUME = 1 | 4 | 16384
"""PAUSE, VOLUME_SET and PLAY, and no VOLUME_MUTE (8): a player that cannot mute."""
_MEDIA_PLAY_PAUSE_VOLUME_MUTE = _MEDIA_PLAY_PAUSE_VOLUME | 8
_COVER_OPEN_CLOSE_POSITION = 1 | 2 | 4
_CLIMATE_TARGET_TEMPERATURE = 1


def elm_cottage(clock: Clock) -> FakeHouse:
    """Build the furnished house. Everything is off, closed, idle or locked to begin with."""
    house = FakeHouse(clock)
    for area in _AREAS:
        house.add_area(area)
    for room, lights in _LIGHTS.items():
        for name, modes in lights.items():
            light = make_entity(f"light.{room}_{name}", area=room, platform="hue")
            house.add_entity(light, "off", supported_color_modes=list(modes))
    _add_comfort(house)
    _add_never_and_witness(house)
    _add_siblings(house)
    add_weather(house, clock)
    add_location(house)
    return house


def _add_comfort(house: FakeHouse) -> None:
    add = house.add_entity
    for scene, room, sets in (
        ("scene.kitchen_cooking", "kitchen", (Elm.kitchen_ceiling, Elm.kitchen_counter)),
        ("scene.lounge_movie", "lounge", (Elm.lounge_lamp,)),
    ):
        entity = make_entity(scene, area=room, platform="homeassistant")
        add(entity, "unknown", entity_id=list[JsonValue](sets))
    add(make_entity("script.goodnight", platform="script", unique_id=GOODNIGHT_SCRIPT.unique_id))
    add(make_entity("script.welcome_home", platform="script", unique_id=WELCOME_SCRIPT.unique_id))
    restart = make_entity(
        "script.restart_home_assistant", platform="script", unique_id=RESTART_SCRIPT.unique_id
    )
    add(restart)
    add(make_entity("script.fountain_off", platform="script", unique_id=FOUNTAIN_SCRIPT.unique_id))
    add(
        make_entity(
            "media_player.kitchen_speaker",
            area="kitchen",
            supported_features=_MEDIA_PLAY_PAUSE_VOLUME_MUTE,
            device_id=KITCHEN_SPEAKER_DEVICE,
        ),
        "idle",
        volume_level=0.3,
    )
    add(
        make_entity(
            "media_player.lounge_speaker",
            area="lounge",
            platform="apple_tv",
            supported_features=_MEDIA_PLAY_PAUSE_VOLUME,
        ),
        "idle",
        volume_level=0.25,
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
    add(make_entity("input_text.house_notice", platform=HOUSE_NOTICE.platform), "")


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
        supported_color_modes=list(ON_OFF),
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


def _add_siblings(house: FakeHouse) -> None:
    """What comes with a device besides the entity a person names: nothing an action can touch."""

    def of_the_plug(entity_id: str, state: str, device_class: str | None = None) -> None:
        entity = make_entity(
            entity_id,
            area="kitchen",
            platform="esphome",
            device_class=device_class,
            device_id=KITCHEN_COUNTER_PLUG_DEVICE,
        )
        house.add_entity(entity, state)

    of_the_plug("switch.kitchen_counter", "off")  # the twin: "Kitchen Counter", as the light is
    of_the_plug("sensor.kitchen_counter_power", "0.0", "power")
    of_the_plug("binary_sensor.kitchen_counter_status", "on", "connectivity")
    of_the_plug("update.kitchen_counter_firmware", "off")
    of_the_plug("button.kitchen_counter_restart", "unknown")
    add = house.add_entity
    add(make_entity("sensor.lounge_lamp_power", area="lounge", device_class="power"), "0.0")
    add(make_entity("update.lounge_lamp_firmware", area="lounge"), "off")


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

    The only client with the household scopes: the lounge node shows what a key without them sees.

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
        announce_from=(AnnounceSource(HOUSE_NOTICE),),
        household=True,
    )


def lounge_node() -> Client:
    """The lounge's voice node. It has NO witness pin, so it can never satisfy the WITNESS tier.

    It has no anchor either, so a sentence that names no area misses the fast path for it.
    """
    return voice_client("lounge-node", area="lounge", announce_from=(AnnounceSource(HOUSE_NOTICE),))


def elm_clients() -> ClientsDocument:
    """The clients.yaml of Elm Cottage, with the hashes of the `*_KEY` test keys above.

    The kitchen node is mid-rotation (two keys); `retired-node` is suspended.
    """
    return clients_document(
        client_entry(kitchen_node(), KITCHEN_NODE_KEY, KITCHEN_NODE_NEXT_KEY),
        client_entry(lounge_node(), LOUNGE_NODE_KEY),
        client_entry(operator_client("laptop"), LAPTOP_KEY),
        client_entry(voice_client("retired-node", area="study", suspended=True), RETIRED_NODE_KEY),
        serial=3,
    )


def elm_policy() -> PolicyDocument:
    """The policy.yaml of Elm Cottage: a NEVER pin, three clamps, four routines, weather, location.

    The key-alone `goodnight` is also said as two phrases: "time for bed", "we're off to bed".
    `restart_home_assistant` needs the button, and asks its own question first (`ask`).
    The key-alone `fountain_off` takes a length of time, 15 minutes to a day (`length`).
    A white is kept between 2200 and 6500 kelvin, and a key alone may give a light a colour.
    Voice nodes may keep up to 20 agent scenes, and its spoken forms are British English, said
    in London's time.
    """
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
            NumericClamp("elm.heating", ClampKind.SET_TEMPERATURE, 16.0, 21.0, stated_maximum=23.0),
            NumericClamp("elm.volume", ClampKind.SET_VOLUME, 0.0, 40.0, stated_maximum=60.0),
            NumericClamp("elm.white", ClampKind.SET_COLOR_TEMP, 2200.0, 6500.0),
        ),
        routines=(
            Routine(
                RoutineId("goodnight"),
                GOODNIGHT_SCRIPT,
                "Good night.",
                key_alone=True,
                about="lights out in every room and the heating turned down",
                phrases=("time for bed", "we're off to bed"),
            ),
            Routine(RoutineId("welcome_home"), WELCOME_SCRIPT, "Welcome home."),
            Routine(
                RoutineId("restart_home_assistant"),
                RESTART_SCRIPT,
                "Restarting Home Assistant.",
                ask=RESTART_QUESTION,
            ),
            Routine(
                RoutineId("fountain_off"),
                FOUNTAIN_SCRIPT,
                "The fountain is off until the morning.",
                key_alone=True,
                about=FOUNTAIN_ABOUT,
                phrases=("turn off the fountain",),
                length=RoutineLength(
                    15,
                    1440,
                    "The fountain is off until {until}.",
                    ("turn off the fountain for {length}",),
                ),
            ),
        ),
        audited_scenes=frozenset({KITCHEN_COOKING_SCENE, LOUNGE_MOVIE_SCENE}),
        weather=ELM_WEATHER,
        location=ELM_LOCATION,
        colors_key_alone=True,
        max_agent_scenes=20,
        spoken=SpokenConfig(SpokenLanguage.EN_GB, "Europe/London"),
    )

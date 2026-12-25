"""What the planner plans: the handler's narrowing, the whole sentence or nothing, the limit of
twelve words, the area context it gives Home Assistant, the caller's own room first, the value."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    AreaId,
    Client,
    ClientId,
    ClientKind,
    EntityId,
    EntityRef,
    LightLook,
    ReasonCode,
    RecogniseSentence,
)
from haso_house.fast_path import MAX_FAST_PATH_WORDS
from haso_house.testing import (
    KITCHEN_SPEAKER,
    KITCHEN_SPEAKER_DEVICE,
    VOICE_SCOPES,
    Elm,
    kitchen_node,
    lounge_node,
    make_entity,
    voice_client,
)
from tests.fast_path.rig import (
    LANGUAGE,
    NOT_SYNCED_YET,
    THIRTEEN_WORDS,
    TWELVE_WORDS,
    build_rig,
    entity_ids,
    heard,
    missed,
    planned,
)

LOUNGE_CEILING = EntityId("light.lounge_ceiling")
BEDROOM_LAMP = EntityId("light.bedroom_lamp")
HALLWAY_PORCH = EntityId("light.hallway_porch")
LIGHTS_ON = "turn on the lights"
ROAMING = Client(ClientId("roaming-node"), ClientKind.VOICE, VOICE_SCOPES, anchor=KITCHEN_SPEAKER)


# ---------------------------------------------------------------- narrowing


async def test_every_surviving_entity_exists_in_the_snapshot() -> None:
    rig = build_rig()
    unsynced = heard("HassTurnOn", NOT_SYNCED_YET, Elm.kitchen_ceiling, area="kitchen")
    rig.teach("kitchen lights on", unsynced)
    snapshot = rig.snapshot()

    plan = planned(await rig.plan("kitchen lights on", snapshot=snapshot))

    assert entity_ids(plan) == [Elm.kitchen_ceiling]
    assert all(snapshot.entities[entity.entity_id] is entity for entity in plan.entities)


async def test_a_state_the_handler_requires_is_read_from_the_snapshot() -> None:
    rig = build_rig()
    rig.teach("pause", heard("HassMediaPause", Elm.kitchen_speaker), area_less=True)

    assert missed(await rig.plan("pause")).reason is ReasonCode.NO_MATCH

    rig.link.house.set_state(Elm.kitchen_speaker, "playing")
    plan = planned(await rig.plan("pause"))
    assert (plan.kind, entity_ids(plan)) == (ActionKind.MEDIA_PAUSE, [Elm.kitchen_speaker])


@pytest.mark.parametrize(
    ("intent", "stray"),
    [
        ("HassTurnOff", Elm.kitchen_speaker),
        ("HassTurnOn", Elm.lounge_blind),
        ("HassTurnOff", EntityId("switch.added_since_the_last_sync")),
    ],
)
async def test_a_target_of_a_domain_the_table_does_not_plan_voids_the_whole_sentence(
    intent: str, stray: EntityId
) -> None:
    rig = build_rig()
    rig.teach("the kitchen", heard(intent, Elm.kitchen_ceiling, stray, area="kitchen"))

    assert missed(await rig.plan("the kitchen")).reason is ReasonCode.NO_MATCH, (
        "the light alone would be switched, reported as done, and the other target left as it was"
    )


# ---------------------------------------------------------------- the limit of twelve words


async def test_a_sentence_one_word_over_the_limit_skips_recognition_and_is_not_recognised() -> None:
    rig = build_rig()
    rig.teach(THIRTEEN_WORDS, heard("HassTurnOn", Elm.kitchen_ceiling))
    assert len(THIRTEEN_WORDS.split()) == MAX_FAST_PATH_WORDS + 1, "or this is not the boundary"

    assert missed(await rig.plan(THIRTEEN_WORDS)).reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(TWELVE_WORDS, id="twelve words"),
        pytest.param("  turn   on\tthe  kitchen \n ceiling   light  ", id="words, not spaces"),
    ],
)
async def test_up_to_twelve_words_are_still_recognised(text: str) -> None:
    rig = build_rig()
    rig.teach(text, heard("HassTurnOn", Elm.kitchen_ceiling))
    assert len(TWELVE_WORDS.split()) == MAX_FAST_PATH_WORDS, "or this is not the boundary"

    assert entity_ids(planned(await rig.plan(text))) == [Elm.kitchen_ceiling]
    assert len(rig.link.asked) == 1


# ---------------------------------------------------------------- area context
#
# A sentence that names no area matches only when the request names the device that heard it. The
# planner sends the device of the client's ANCHOR, but only while that anchor stands in the room
# the client's key says it lives in: the caller's area always comes from its key, never from
# whatever Home Assistant's device registry says today.


@pytest.mark.parametrize(
    ("client", "speaker_stands_in"),
    [
        pytest.param(lounge_node(), "kitchen", id="the lounge node has no anchor"),
        pytest.param(
            voice_client(anchor=EntityRef("media_player", "demo", "elm-sold-speaker")),
            "kitchen",
            id="the anchor does not resolve",
        ),
        pytest.param(
            voice_client(anchor=EntityRef("light", "hue", "elm-kitchen-ceiling")),
            "kitchen",
            id="the anchor entity has no device",
        ),
        pytest.param(kitchen_node(), "lounge", id="the anchor stands in another room"),
        pytest.param(kitchen_node(), None, id="the anchor stands in no room"),
        pytest.param(ROAMING, None, id="no room on the key and none on the anchor is no match"),
    ],
)
async def test_without_a_usable_anchor_no_device_is_sent_and_the_sentence_is_not_recognised(
    client: Client, speaker_stands_in: str | None
) -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", LOUNGE_CEILING, area="lounge"), area_less=True)
    speaker = rig.snapshot().entities[Elm.kitchen_speaker]
    area = AreaId(speaker_stands_in) if speaker_stands_in else None
    rig.link.house.update_entity(replace(speaker, area_id=area))

    miss = missed(await rig.plan(LIGHTS_ON, client))

    assert miss.reason is ReasonCode.NOT_RECOGNISED, "not the lounge's lights, said in the kitchen"
    assert rig.link.asked == [
        RecogniseSentence(LIGHTS_ON, LANGUAGE, None),
        RecogniseSentence("turn on the light", LANGUAGE, None),
    ], "the miss is asked again in the singular, and with no device either"


async def test_the_callers_language_reaches_the_house_as_it_was_given() -> None:
    rig = build_rig()
    rig.teach("doe de lampen aan", heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)

    planned(await rig.plan("doe de lampen aan", kitchen_node(), language="nl"))

    assert rig.link.asked == [RecogniseSentence("doe de lampen aan", "nl", KITCHEN_SPEAKER_DEVICE)]
    assert LANGUAGE != "nl", "the default would prove nothing"


# ---------------------------------------------------------------- the caller's own room


async def test_with_nothing_in_the_callers_room_one_clear_place_elsewhere_is_kept() -> None:
    rig = build_rig()
    rig.teach("turn on the lamp", heard("HassTurnOn", Elm.lounge_lamp, name="lamp"))
    rig.teach("lounge lights", heard("HassTurnOn", Elm.lounge_lamp, LOUNGE_CEILING))

    one = planned(await rig.plan("turn on the lamp", kitchen_node()))
    one_room = planned(await rig.plan("lounge lights", kitchen_node()))

    assert entity_ids(one) == [Elm.lounge_lamp], "whether the kitchen may do that is policy's call"
    assert entity_ids(one_room) == [Elm.lounge_lamp, LOUNGE_CEILING]


async def test_the_same_name_in_two_other_rooms_is_nobodys_clear_meaning() -> None:
    rig = build_rig()
    lamps = heard("HassTurnOn", Elm.lounge_lamp, BEDROOM_LAMP, name="lamp")
    rig.teach("turn on the lamp", lamps)

    miss = missed(await rig.plan("turn on the lamp", kitchen_node()))
    from_the_lounge = planned(await rig.plan("turn on the lamp", lounge_node()))

    assert miss.reason is ReasonCode.NO_MATCH, "two rooms would switch where one was meant"
    assert entity_ids(from_the_lounge) == [Elm.lounge_lamp], "its own room settles it"


@pytest.mark.parametrize("place", ["area", "floor"])
async def test_a_sentence_that_named_a_place_is_not_pulled_back_to_the_callers_room(
    place: str,
) -> None:
    rig = build_rig()
    named = heard("HassTurnOn", LOUNGE_CEILING, Elm.kitchen_ceiling, **{place: "somewhere"})
    rig.teach("turn on the lights somewhere", named)

    plan = planned(await rig.plan("turn on the lights somewhere", kitchen_node()))

    assert entity_ids(plan) == [LOUNGE_CEILING, Elm.kitchen_ceiling]


async def test_all_the_lights_is_every_light_and_not_those_of_the_callers_room() -> None:
    # Home Assistant fills `domain` and nothing else for "... everywhere", as it does for "all".
    rig = build_rig()
    lights = (Elm.kitchen_ceiling, LOUNGE_CEILING, BEDROOM_LAMP)
    rig.teach("turn off all the lights", heard("HassTurnOff", *lights, domain="light"))

    plan = planned(await rig.plan("turn off all the lights"))

    assert entity_ids(plan) == list(lights)


async def test_all_the_lights_is_not_planned_when_one_of_them_is_not_known_here() -> None:
    # Home Assistant offers a light this server cannot see. Switching the others is not "all".
    rig = build_rig()
    lights = (Elm.kitchen_ceiling, NOT_SYNCED_YET)
    rig.teach("turn off all the lights", heard("HassTurnOff", *lights, domain="light"))

    assert missed(await rig.plan("turn off all the lights")).reason is ReasonCode.NO_MATCH


async def test_a_kind_of_device_with_a_name_is_still_the_one_in_the_callers_room() -> None:
    rig = build_rig()
    both = (Elm.kitchen_ceiling, LOUNGE_CEILING)
    rig.teach("ceiling off", heard("HassTurnOff", *both, domain="light", name="Ceiling"))

    assert entity_ids(planned(await rig.plan("ceiling off"))) == [Elm.kitchen_ceiling]


async def test_a_rejected_candidate_in_the_callers_room_does_not_hide_a_target_elsewhere() -> None:
    rig = build_rig()
    shutter = make_entity("cover.kitchen_shutter", area="kitchen")
    rig.link.house.add_entity(shutter, "closed")
    half = heard("HassSetPosition", shutter.entity_id, Elm.lounge_blind, position="50")
    rig.teach("blinds half way", half)

    plan = planned(await rig.plan("blinds half way", kitchen_node()))

    assert entity_ids(plan) == [Elm.lounge_blind], "the shutter cannot be set to a position"
    assert (plan.kind, plan.value, plan.unit) == (ActionKind.SET_POSITION, 50.0, "%")


async def test_a_caller_without_a_room_gets_one_clear_place_or_nothing() -> None:
    rig = build_rig()
    garden = make_entity("light.garden_string")
    rig.link.house.add_entity(garden)
    rig.teach("fairy lights on", heard("HassTurnOn", garden.entity_id))
    rig.teach("hallway on", heard("HassTurnOn", Elm.hallway_ceiling, HALLWAY_PORCH))
    rig.teach("some lights on", heard("HassTurnOn", garden.entity_id, Elm.hallway_ceiling))

    alone = planned(await rig.plan("fairy lights on", ROAMING))
    one_room = planned(await rig.plan("hallway on", ROAMING))
    spread = missed(await rig.plan("some lights on", ROAMING))

    assert entity_ids(alone) == [garden.entity_id]
    assert entity_ids(one_room) == [Elm.hallway_ceiling, HALLWAY_PORCH]
    assert spread.reason is ReasonCode.NO_MATCH, (
        "a light that has no area is not 'in the room' of a caller that has none"
    )


async def test_several_entities_that_have_no_area_are_not_one_clear_place() -> None:
    rig = build_rig()
    string, spot = make_entity("light.garden_string"), make_entity("light.garden_spot")
    rig.link.house.add_entity(string)
    rig.link.house.add_entity(spot)
    rig.teach("garden lights on", heard("HassTurnOn", string.entity_id, spot.entity_id))

    assert missed(await rig.plan("garden lights on", kitchen_node())).reason is ReasonCode.NO_MATCH


# ---------------------------------------------------------------- the value


@pytest.mark.parametrize(
    "slots",
    [{}, {"brightness": "bright"}, {"brightness": "nan"}, {"brightness": "inf"}],
    ids=str,
)
async def test_a_sentence_whose_value_is_missing_or_not_a_finite_number_is_not_actionable(
    slots: dict[str, str],
) -> None:
    rig = build_rig()
    rig.teach("make the kitchen ceiling nicer", heard("HassLightSet", Elm.kitchen_ceiling, **slots))

    assert missed(await rig.plan("make the kitchen ceiling nicer")).reason is (
        ReasonCode.NOT_ACTIONABLE
    )


# ---------------------------------------------------------------- a look


KITCHEN_TABLE = EntityId("light.kitchen_table")


@pytest.mark.parametrize(
    ("slots", "look"),
    [
        ({"color": "red"}, LightLook(color=(255, 0, 0))),
        ({"color": "Turquoise", "brightness": "30"}, LightLook(30.0, color=(64, 224, 208))),
        ({"temperature": "2700"}, LightLook(color_temp=2700.0)),
        ({"temperature": "warm"}, LightLook(color_temp=2700.0)),
        ({"temperature": "4000", "brightness": "50"}, LightLook(50.0, color_temp=4000.0)),
    ],
    ids=str,
)
async def test_a_light_given_a_colour_or_a_white_is_planned_as_set_light(
    slots: dict[str, str], look: LightLook
) -> None:
    rig = build_rig()
    rig.teach("make the kitchen table nice", heard("HassLightSet", KITCHEN_TABLE, **slots))

    plan = planned(await rig.plan("make the kitchen table nice"))

    assert (plan.intent, plan.kind, plan.look) == ("HassLightSet", ActionKind.SET_LIGHT, look)
    assert (plan.value, plan.unit) == (None, None)
    assert entity_ids(plan) == [KITCHEN_TABLE]


@pytest.mark.parametrize(
    "slots",
    [
        {"color": "black"},
        {"color": "sunset"},
        {"temperature": "hot"},
        {"temperature": "nan"},
        {"color": "red", "brightness": "bright"},
    ],
    ids=str,
)
async def test_a_look_with_a_slot_this_server_cannot_read_is_not_actionable(
    slots: dict[str, str],
) -> None:
    # The whole sentence, or nothing: a colour that would be dropped is not "red without it".
    rig = build_rig()
    rig.teach("make the kitchen table nice", heard("HassLightSet", KITCHEN_TABLE, **slots))

    assert missed(await rig.plan("make the kitchen table nice")).reason is (
        ReasonCode.NOT_ACTIONABLE
    )


async def test_a_brightness_alone_is_still_planned_as_set_brightness() -> None:
    rig = build_rig()
    rig.teach("dim the kitchen table", heard("HassLightSet", KITCHEN_TABLE, brightness="20"))

    plan = planned(await rig.plan("dim the kitchen table"))

    assert (plan.kind, plan.value, plan.unit, plan.look) == (
        ActionKind.SET_BRIGHTNESS,
        20.0,
        "%",
        None,
    )


async def test_a_look_is_narrowed_and_placed_as_any_sentence_is() -> None:
    # A colour for "the lights" from the kitchen: the kitchen's lights, never another room's.
    rig = build_rig()
    candidates = (KITCHEN_TABLE, Elm.kitchen_ceiling, LOUNGE_CEILING)
    rig.teach(
        "make the lights red", heard("HassLightSet", *candidates, color="red"), area_less=True
    )

    plan = planned(await rig.plan("make the lights red"))

    assert entity_ids(plan) == [KITCHEN_TABLE, Elm.kitchen_ceiling]
    assert plan.kind is ActionKind.SET_LIGHT

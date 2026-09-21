"""What the planner plans: the handler's narrowing, the whole sentence or nothing, the three
misses, the area context it gives Home Assistant, the caller's own room first, and the value."""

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
    FastPathPlan,
    InvalidValueError,
    ReasonCode,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
)
from haso_house.fast_path import MAX_FAST_PATH_WORDS
from haso_house.ports import UtterancePlanner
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
    STUDY_HATCH,
    THIRTEEN_WORDS,
    TWELVE_WORDS,
    build_rig,
    entity_ids,
    heard,
    missed,
    planned,
)

LOUNGE_CEILING = EntityId("light.lounge_ceiling")
KITCHEN_COUNTER = EntityId("light.kitchen_counter")
BEDROOM_LAMP = EntityId("light.bedroom_lamp")
HALLWAY_PORCH = EntityId("light.hallway_porch")
LIGHTS_ON = "turn on the lights"
ROAMING = Client(ClientId("roaming-node"), ClientKind.VOICE, VOICE_SCOPES, anchor=KITCHEN_SPEAKER)


def test_the_planner_fits_the_utterance_planner_port() -> None:
    planner: UtterancePlanner = build_rig().planner

    assert planner is not None


# ---------------------------------------------------------------- narrowing


async def test_a_cover_without_set_position_is_dropped_from_a_position_sentence() -> None:
    rig = build_rig()
    half = heard("HassSetPosition", Elm.lounge_blind, STUDY_HATCH, domain="cover", position="50")
    rig.teach("set the blinds to fifty percent", half)

    plan = planned(await rig.plan("set the blinds to fifty percent"))

    assert entity_ids(plan) == [Elm.lounge_blind]
    assert (plan.kind, plan.value, plan.unit) == (ActionKind.SET_POSITION, 50.0, "%")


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
        ("HassTurnOn", Elm.server_rack),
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


# ---------------------------------------------------------------- the three misses


async def test_nothing_recognised_is_not_recognised() -> None:
    rig = build_rig()
    rig.teach("builtin without an intent", Recognition(RecognitionSource.BUILTIN))

    assert missed(await rig.plan("what is the meaning of life")).reason is (
        ReasonCode.NOT_RECOGNISED
    )
    assert missed(await rig.plan("builtin without an intent")).reason is ReasonCode.NOT_RECOGNISED


@pytest.mark.parametrize(
    "reading",
    [
        Recognition(RecognitionSource.TRIGGER, "automation", candidates=(Elm.kitchen_ceiling,)),
        Recognition(RecognitionSource.TRIGGER, "HassTurnOn", candidates=(Elm.kitchen_ceiling,)),
        heard("HassStartTimer", minutes="5"),
        heard("HassGetState", Elm.kitchen_ceiling, name="kitchen ceiling"),
        heard("OrderPizza", Elm.kitchen_ceiling),
    ],
)
async def test_a_trigger_a_timer_or_an_intent_with_no_house_target_is_not_actionable(
    reading: Recognition,
) -> None:
    rig = build_rig()
    rig.teach("say the words", reading)

    assert missed(await rig.plan("say the words")).reason is ReasonCode.NOT_ACTIONABLE


async def test_a_match_whose_candidates_are_all_filtered_out_is_no_match() -> None:
    rig = build_rig()
    rig.teach("turn on the server rack", heard("HassTurnOn", Elm.server_rack, name="server rack"))
    rig.teach("hatch half way", heard("HassSetPosition", STUDY_HATCH, position="50"))
    rig.teach("turn on nothing", heard("HassTurnOn"))

    assert missed(await rig.plan("turn on the server rack")).reason is ReasonCode.NO_MATCH
    assert missed(await rig.plan("hatch half way")).reason is ReasonCode.NO_MATCH
    assert missed(await rig.plan("turn on nothing")).reason is ReasonCode.NO_MATCH


def test_a_plan_with_no_entity_cannot_even_be_constructed() -> None:
    with pytest.raises(InvalidValueError):
        FastPathPlan("HassTurnOn", ActionKind.TURN_ON, ())


def test_the_word_limit_is_twelve() -> None:
    assert MAX_FAST_PATH_WORDS == 12
    assert (len(TWELVE_WORDS.split()), len(THIRTEEN_WORDS.split())) == (12, 13)


async def test_a_sentence_over_twelve_words_skips_recognition_and_is_not_recognised() -> None:
    rig = build_rig()
    rig.teach(THIRTEEN_WORDS, heard("HassTurnOn", Elm.kitchen_ceiling))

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

    assert entity_ids(planned(await rig.plan(text))) == [Elm.kitchen_ceiling]
    assert len(rig.link.asked) == 1


# ---------------------------------------------------------------- area context
#
# A sentence that names no area matches only when the request names the device that heard it. The
# planner sends the device of the client's ANCHOR, but only while that anchor stands in the room
# the client's key says it lives in: the caller's area always comes from its key, never from
# whatever Home Assistant's device registry says today.


async def test_the_kitchen_node_sends_its_anchors_device_and_an_area_less_sentence_matches() -> (
    None
):
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling, KITCHEN_COUNTER), area_less=True)

    plan = planned(await rig.plan(LIGHTS_ON, kitchen_node()))

    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, KITCHEN_SPEAKER_DEVICE)]
    assert entity_ids(plan) == [Elm.kitchen_ceiling, KITCHEN_COUNTER]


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
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)]


async def test_the_anchor_is_found_by_reference_so_a_rename_changes_nothing() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)
    rig.link.house.rename(Elm.kitchen_speaker, EntityId("media_player.worktop_radio"))

    planned(await rig.plan(LIGHTS_ON, kitchen_node()))

    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, KITCHEN_SPEAKER_DEVICE)]


async def test_the_callers_language_reaches_the_house_as_it_was_given() -> None:
    rig = build_rig()
    rig.teach("doe de lampen aan", heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)

    planned(await rig.plan("doe de lampen aan", kitchen_node(), language="nl"))

    assert rig.link.asked == [RecogniseSentence("doe de lampen aan", "nl", KITCHEN_SPEAKER_DEVICE)]
    assert LANGUAGE != "nl", "the default would prove nothing"


# ---------------------------------------------------------------- the caller's own room


async def test_a_sentence_that_named_no_area_keeps_only_candidates_in_the_callers_room() -> None:
    rig = build_rig()
    ceilings = heard(
        "HassTurnOn", LOUNGE_CEILING, Elm.kitchen_ceiling, Elm.hallway_ceiling, name="ceiling"
    )
    rig.teach("turn on the ceiling light", ceilings)

    from_kitchen = planned(await rig.plan("turn on the ceiling light", kitchen_node()))
    from_lounge = planned(await rig.plan("turn on the ceiling light", lounge_node()))

    assert entity_ids(from_kitchen) == [Elm.kitchen_ceiling]
    assert entity_ids(from_lounge) == [LOUNGE_CEILING]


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


async def test_a_rejected_candidate_in_the_callers_room_does_not_hide_a_target_elsewhere() -> None:
    rig = build_rig()
    shutter = make_entity("cover.kitchen_shutter", area="kitchen")
    rig.link.house.add_entity(shutter, "closed")
    half = heard("HassSetPosition", shutter.entity_id, Elm.lounge_blind, position="50")
    rig.teach("blinds half way", half)

    plan = planned(await rig.plan("blinds half way", kitchen_node()))

    assert entity_ids(plan) == [Elm.lounge_blind], "the shutter cannot be set to a position"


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


# ---------------------------------------------------------------- what a plan holds


async def test_the_plan_carries_the_intent_the_entities_and_the_value_from_the_slot() -> None:
    rig = build_rig()
    dim = heard("HassLightSet", Elm.kitchen_ceiling, name="kitchen ceiling", brightness="40")
    rig.teach("dim the kitchen ceiling to forty percent", dim)
    snapshot = rig.snapshot()

    plan = await rig.plan("dim the kitchen ceiling to forty percent", snapshot=snapshot)

    assert plan == FastPathPlan(
        intent="HassLightSet",
        kind=ActionKind.SET_BRIGHTNESS,
        entities=(snapshot.entities[Elm.kitchen_ceiling],),
        value=40.0,
        unit="%",
    )


async def test_a_temperature_keeps_its_decimals_and_names_no_unit() -> None:
    rig = build_rig()
    warm = heard("HassClimateSetTemperature", Elm.lounge_thermostat, temperature="21.5")
    rig.teach("set the lounge to twenty one and a half", warm)

    plan = planned(await rig.plan("set the lounge to twenty one and a half"))

    assert (plan.kind, plan.value, plan.unit) == (ActionKind.SET_TEMPERATURE, 21.5, None)


async def test_an_intent_without_a_value_slot_carries_no_value() -> None:
    rig = build_rig()
    rig.teach("kitchen ceiling off", heard("HassTurnOff", Elm.kitchen_ceiling, brightness="40"))

    plan = planned(await rig.plan("kitchen ceiling off"))

    assert (plan.intent, plan.kind, plan.value, plan.unit) == (
        "HassTurnOff",
        ActionKind.TURN_OFF,
        None,
        None,
    )


@pytest.mark.parametrize(
    "slots",
    [{}, {"color": "red"}, {"brightness": "bright"}]
    + [{"brightness": text} for text in ("nan", "inf", "-inf")],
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

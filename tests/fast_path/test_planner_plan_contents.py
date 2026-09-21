"""The planner's targets and values: the caller's own room first, and what a plan holds."""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.clients import Client, ClientKind
from haso_house.domain.ids import ClientId, EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathPlan
from haso_house.testing.builders import VOICE_SCOPES, make_entity
from haso_house.testing.elm_cottage import Elm, kitchen_node, lounge_node
from tests.fast_path.rig import build_rig, entity_ids, heard, missed, planned

LOUNGE_CEILING = EntityId("light.lounge_ceiling")
BEDROOM_LAMP = EntityId("light.bedroom_lamp")
HALLWAY_PORCH = EntityId("light.hallway_porch")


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
    roomless = Client(ClientId("roaming-node"), ClientKind.VOICE, VOICE_SCOPES)

    alone = planned(await rig.plan("fairy lights on", roomless))
    one_room = planned(await rig.plan("hallway on", roomless))
    spread = missed(await rig.plan("some lights on", roomless))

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
    rig.teach("kitchen ceiling on", heard("HassTurnOn", Elm.kitchen_ceiling, brightness="40"))

    plan = planned(await rig.plan("kitchen ceiling on"))

    assert (plan.intent, plan.kind, plan.value, plan.unit) == (
        "HassTurnOn",
        ActionKind.TURN_ON,
        None,
        None,
    )


@pytest.mark.parametrize("slots", [{}, {"color": "red"}, {"brightness": "bright"}])
async def test_a_sentence_whose_value_is_missing_or_not_a_number_is_not_actionable(
    slots: dict[str, str],
) -> None:
    rig = build_rig()
    rig.teach("make the kitchen ceiling nicer", heard("HassLightSet", Elm.kitchen_ceiling, **slots))

    assert missed(await rig.plan("make the kitchen ceiling nicer")).reason is (
        ReasonCode.NOT_ACTIONABLE
    )


@pytest.mark.parametrize("text", ["nan", "inf", "-inf"])
async def test_a_value_that_is_not_a_finite_number_is_not_actionable(text: str) -> None:
    rig = build_rig()
    rig.teach("blinds to infinity", heard("HassSetPosition", Elm.lounge_blind, position=text))

    assert missed(await rig.plan("blinds to infinity")).reason is ReasonCode.NOT_ACTIONABLE

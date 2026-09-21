"""The planner: narrowing as the handler would, the whole sentence or nothing, the three misses."""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathPlan, Recognition, RecognitionSource
from haso_house.ports.actuation_path import UtterancePlanner
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import Elm
from tests.fast_path.rig import THIRTEEN_WORDS, build_rig, entity_ids, heard, missed, planned

STUDY_HATCH = EntityId("cover.study_hatch")
LOUNGE_TV = EntityId("media_player.lounge_tv")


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
    ghost = EntityId("light.added_since_the_last_sync")
    rig.teach("kitchen lights on", heard("HassTurnOn", ghost, Elm.kitchen_ceiling, area="kitchen"))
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


# ---------------------------------------------------------------- the whole sentence, or nothing


async def test_a_target_of_a_domain_the_table_does_not_plan_voids_the_whole_sentence() -> None:
    rig = build_rig()
    rig.link.house.add_entity(make_entity("light.lounge_telly_backlight", area="lounge"), "on")
    telly = heard("HassTurnOff", LOUNGE_TV, EntityId("light.lounge_telly_backlight"), name="telly")
    rig.teach("turn off the telly", telly)

    miss = missed(await rig.plan("turn off the telly"))

    assert miss.reason is ReasonCode.NO_MATCH, (
        "the backlight alone would go off, be reported as done, and the television stay on"
    )


@pytest.mark.parametrize(
    ("intent", "stray"),
    [
        ("HassTurnOff", Elm.kitchen_speaker),
        ("HassTurnOn", Elm.server_rack),
        ("HassTurnOn", Elm.lounge_blind),
        ("HassTurnOff", EntityId("switch.added_since_the_last_sync")),
    ],
)
async def test_one_stray_domain_is_enough_whether_or_not_the_snapshot_knows_it(
    intent: str, stray: EntityId
) -> None:
    rig = build_rig()
    rig.teach("the kitchen", heard(intent, Elm.kitchen_ceiling, stray, area="kitchen"))

    assert missed(await rig.plan("the kitchen")).reason is ReasonCode.NO_MATCH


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
        heard("HassCancelAllTimers"),
        heard("HassGetState", Elm.kitchen_ceiling, name="kitchen ceiling"),
        heard("HassNevermind"),
        heard("HassGetCurrentTime"),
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


async def test_a_sentence_over_twelve_words_skips_recognition_and_is_not_recognised() -> None:
    rig = build_rig()
    rig.teach(THIRTEEN_WORDS, heard("HassTurnOn", Elm.kitchen_ceiling))

    assert missed(await rig.plan(THIRTEEN_WORDS)).reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == []

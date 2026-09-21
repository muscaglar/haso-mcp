"""Area context: what the planner tells Home Assistant about who is asking, and when it must not.

A sentence that names no area ("turn on the lights") matches only when the request names the
device that heard it. The planner sends the device of the client's ANCHOR, but only while that
anchor stands in the room the client's key says it lives in: the caller's area always comes from
its key, never from whatever Home Assistant's device registry says today.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain.clients import Client, ClientKind
from haso_house.domain.entities import EntityRef
from haso_house.domain.ha_requests import RecogniseSentence
from haso_house.domain.ids import AreaId, ClientId, EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.testing.builders import VOICE_SCOPES, voice_client
from haso_house.testing.elm_cottage import (
    KITCHEN_SPEAKER,
    KITCHEN_SPEAKER_DEVICE,
    Elm,
    kitchen_node,
    lounge_node,
)
from tests.fast_path.rig import LANGUAGE, Rig, build_rig, entity_ids, heard, missed, planned

LIGHTS_ON = "turn on the lights"
LOUNGE_CEILING = EntityId("light.lounge_ceiling")
KITCHEN_COUNTER = EntityId("light.kitchen_counter")


def _move_the_kitchen_speaker(rig: Rig, area: str | None) -> None:
    speaker = rig.snapshot().entities[Elm.kitchen_speaker]
    rig.link.house.update_entity(replace(speaker, area_id=AreaId(area) if area else None))


async def test_the_kitchen_node_sends_its_anchors_device_and_an_area_less_sentence_matches() -> (
    None
):
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling, KITCHEN_COUNTER), area_less=True)

    plan = planned(await rig.plan(LIGHTS_ON, kitchen_node()))

    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, KITCHEN_SPEAKER_DEVICE)]
    assert entity_ids(plan) == [Elm.kitchen_ceiling, KITCHEN_COUNTER]


async def test_the_lounge_node_has_no_anchor_so_the_same_sentence_is_not_recognised() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", LOUNGE_CEILING), area_less=True)

    miss = missed(await rig.plan(LIGHTS_ON, lounge_node()))

    assert miss.reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)]


async def test_an_anchor_that_does_not_resolve_sends_no_device() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)
    lost = voice_client(anchor=EntityRef("media_player", "demo", "elm-sold-speaker"))

    miss = missed(await rig.plan(LIGHTS_ON, lost))

    assert miss.reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)]


async def test_an_anchor_entity_without_a_device_sends_no_device() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)
    on_a_lamp = voice_client(anchor=EntityRef("light", "hue", "elm-kitchen-ceiling"))

    assert missed(await rig.plan(LIGHTS_ON, on_a_lamp)).reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)]


async def test_the_anchor_is_found_by_reference_so_a_rename_changes_nothing() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)
    rig.link.house.rename(Elm.kitchen_speaker, EntityId("media_player.worktop_radio"))

    planned(await rig.plan(LIGHTS_ON, kitchen_node()))

    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, KITCHEN_SPEAKER_DEVICE)]


# ---------------------------------------------------------------- the area comes from the key


async def test_an_anchor_that_stands_in_another_room_sends_no_device() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", LOUNGE_CEILING, area="lounge"), area_less=True)
    _move_the_kitchen_speaker(rig, "lounge")

    miss = missed(await rig.plan(LIGHTS_ON, kitchen_node()))

    assert miss.reason is ReasonCode.NOT_RECOGNISED, "not the lounge's lights, said in the kitchen"
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)]


async def test_an_anchor_that_stands_in_no_room_sends_no_device() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)
    _move_the_kitchen_speaker(rig, None)

    assert missed(await rig.plan(LIGHTS_ON, kitchen_node())).reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)]


async def test_a_client_without_a_room_has_no_usable_anchor() -> None:
    rig = build_rig()
    rig.teach(LIGHTS_ON, heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)
    _move_the_kitchen_speaker(rig, None)
    roaming = Client(
        ClientId("roaming-node"), ClientKind.VOICE, VOICE_SCOPES, anchor=KITCHEN_SPEAKER
    )

    assert missed(await rig.plan(LIGHTS_ON, roaming)).reason is ReasonCode.NOT_RECOGNISED
    assert rig.link.asked == [RecogniseSentence(LIGHTS_ON, LANGUAGE, None)], (
        "no room on the key and none on the anchor is not a match of rooms"
    )


# ---------------------------------------------------------------- the caller's language


async def test_the_callers_language_reaches_the_house_as_it_was_given() -> None:
    rig = build_rig()
    rig.teach("doe de lampen aan", heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)

    planned(await rig.plan("doe de lampen aan", kitchen_node(), language="nl"))

    assert rig.link.asked == [RecogniseSentence("doe de lampen aan", "nl", KITCHEN_SPEAKER_DEVICE)]
    assert LANGUAGE != "nl", "the default would prove nothing"

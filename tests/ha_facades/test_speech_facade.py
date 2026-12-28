"""`SpeechHa`: the owner's ONE speech script, the rooms household.yaml names, and nothing to aim.

A script can do anything, so the facade that starts one is where a wide door would open. It has
none: the script is fixed when the facade is built, the room must be a configured one, and the
one request it builds can name a script and nothing else.
"""

from __future__ import annotations

import inspect

import pytest

from haso_house.domain import (
    CallService,
    EntityId,
    EntityRef,
    InvalidValueError,
    StartSpeechScript,
)
from haso_house.ha import SpeechHa
from haso_house.ports import HouseNotSyncedError, HouseUnavailableError
from haso_house.testing import Elm, make_entity
from tests.ha_facades.voice_rig import VoiceRig, voice_rig

SPEAK = EntityRef("script", "script", "elm-speak-in-room")
SPEAKER = EntityId("script.speak_in_room")
ROOMS = ("Kitchen", "Snug")


def _rig(script: EntityRef = SPEAK) -> tuple[VoiceRig, SpeechHa]:
    rig = voice_rig()
    rig.house.add_entity(make_entity(SPEAKER, platform="script", unique_id=SPEAK.unique_id))
    rig.resync()
    return rig, SpeechHa(rig.link, rig.view, script, ROOMS)


def test_the_facade_offers_a_look_and_one_call_that_takes_no_script_service_or_entity() -> None:
    public = {name for name, _ in inspect.getmembers(SpeechHa) if not name.startswith("_")}

    assert public == {"check", "speak"}
    assert list(inspect.signature(SpeechHa.check).parameters) == ["self"]
    assert list(inspect.signature(SpeechHa.speak).parameters) == ["self", "room", "message"]


async def test_it_starts_the_configured_script_with_two_variables_and_nothing_else() -> None:
    rig, speech = _rig()
    before = rig.house.states()

    await speech.speak("Snug", "Dinner is ready.")

    assert rig.link.asked == [StartSpeechScript(SPEAKER, "Snug", "Dinner is ready.")]
    assert rig.link.timeouts == [10.0]
    assert rig.house.script_runs == [(SPEAKER, {"room": "Snug", "message": "Dinner is ready."})]
    assert not [request for request in rig.link.asked if isinstance(request, CallService)]
    assert rig.link.service_calls == () and rig.house.states() == before


@pytest.mark.parametrize("room", ["snug", "Snug ", "Attic", "script.goodnight", ""])
async def test_a_room_household_yaml_does_not_name_as_written_is_refused_before_anything_leaves(
    room: str,
) -> None:
    # The use case hands on the CONFIGURED spelling; anything else reaching here is a bug.
    rig, speech = _rig()

    with pytest.raises(InvalidValueError):
        await speech.speak(room, "Dinner is ready.")

    assert rig.link.asked == [] and rig.house.script_runs == []


@pytest.mark.parametrize(
    "script",
    [
        pytest.param(EntityRef("script", "script", "set-up-again"), id="gone"),
        pytest.param(EntityRef("light", "hue", "elm-kitchen-ceiling"), id="not-a-script"),
    ],
)
async def test_a_reference_that_names_no_one_script_is_unavailable_and_asks_nothing(
    script: EntityRef,
) -> None:
    # Built (wrongly) with a light's reference, the lowest layer still refuses: it starts scripts.
    rig, speech = _rig(script)

    with pytest.raises(HouseUnavailableError):
        await speech.speak("Kitchen", "Dinner is ready.")
    with pytest.raises(HouseUnavailableError):
        speech.check()

    assert rig.link.asked == [] and rig.house.script_runs == []
    assert rig.state(Elm.kitchen_ceiling) == "off"


async def test_the_script_it_was_built_with_is_the_only_one_it_can_ever_start() -> None:
    # There is no parameter that names a script: whatever the caller says, it is this one.
    rig, speech = _rig(EntityRef("script", "script", "elm-goodnight"))

    await speech.speak("Kitchen", "Dinner is ready.")

    assert rig.link.asked == [StartSpeechScript(Elm.goodnight, "Kitchen", "Dinner is ready.")]
    assert [entity_id for entity_id, _ in rig.house.script_runs] == [Elm.goodnight]


async def test_a_reference_two_entities_carry_and_an_unsynced_mirror_start_nothing() -> None:
    rig, speech = _rig()
    twin = EntityId("script.speak_in_room_2")
    rig.house.add_entity(make_entity(twin, platform="script", unique_id=SPEAK.unique_id))
    rig.resync()

    with pytest.raises(HouseUnavailableError):
        await speech.speak("Kitchen", "Dinner is ready.")
    rig.view.replace(None)
    with pytest.raises(HouseNotSyncedError):
        await speech.speak("Kitchen", "Dinner is ready.")
    with pytest.raises(HouseNotSyncedError):
        speech.check()

    assert rig.link.asked == [] and rig.house.script_runs == []

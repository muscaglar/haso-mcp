"""The reads a voice client may cause: recognition without execution, and recorder reads."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import FetchHistory, FetchStatistics, RecogniseSentence
from haso_house.domain.never import NeverRules
from haso_house.domain.policy_rules import AuditedTargets
from haso_house.domain.recognition import Recognition, RecognitionSource
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ha.voice_ha import VoiceHa
from haso_house.ports.ha_link import HaRequestTimeoutError
from haso_house.testing.elm_cottage import KITCHEN_SPEAKER_DEVICE, Elm, elm_policy
from tests.ha_facades.voice_rig import last_hour, voice_rig

LIGHTS_ON = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))


async def test_recognise_passes_the_anchor_device_through_and_executes_nothing() -> None:
    rig = voice_rig()
    rig.house.script_sentence("turn on the lights", LIGHTS_ON, needs_area_context=True)

    without_device = await rig.voice.recognise("turn on the lights", "en-GB")
    with_device = await rig.voice.recognise("turn on the lights", "en-GB", KITCHEN_SPEAKER_DEVICE)

    assert not without_device.matched
    assert with_device == LIGHTS_ON
    assert rig.link.asked == [
        RecogniseSentence("turn on the lights", "en-GB"),
        RecogniseSentence("turn on the lights", "en-GB", KITCHEN_SPEAKER_DEVICE),
    ]
    assert rig.link.timeouts == [3.0, 3.0]
    assert rig.link.service_calls == ()
    assert rig.state(Elm.kitchen_ceiling) == "off"


async def test_recognise_refuses_an_empty_sentence_before_anything_is_asked() -> None:
    rig = voice_rig()

    with pytest.raises(InvalidValueError):
        await rig.voice.recognise("   ", "en-GB")

    assert rig.link.asked == []


async def test_history_and_statistics_are_read_with_the_voice_budget() -> None:
    rig = voice_rig()
    window = last_hour(rig.clock, Elm.kitchen_temperature)

    history = await rig.voice.history(window)
    statistics = await rig.voice.statistics(window)

    assert [sample.state for sample in history] == ["20.5"]
    assert statistics[0].maximum == 20.5
    assert rig.link.asked == [FetchHistory(window), FetchStatistics(window)]
    assert rig.link.timeouts == [3.0, 3.0]


async def test_the_budgets_are_the_constructors_not_constants() -> None:
    rig = voice_rig()
    hurried = VoiceHa(
        rig.link,
        rig.view,
        NeverRules.with_additions(),
        AuditedTargets.of(elm_policy()),
        rig.telemetry,
        call_timeout_s=2.0,
        read_timeout_s=1.0,
        clock=rig.clock,
    )

    await hurried.recognise("hello", "en-GB")
    await hurried.history(last_hour(rig.clock, Elm.kitchen_temperature))
    await hurried.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,)))

    assert rig.link.timeouts == [1.0, 1.0, 2.0]


async def test_a_held_history_read_times_out_after_three_virtual_seconds() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    read = asyncio.ensure_future(rig.voice.history(window))

    await rig.clock.advance(2.9)
    assert not read.done()
    await rig.clock.advance(0.1)

    assert read.done(), "three virtual seconds are the whole voice budget"
    with pytest.raises(HaRequestTimeoutError):
        await read

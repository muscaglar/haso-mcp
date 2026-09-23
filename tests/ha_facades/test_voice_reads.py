"""Voice reads: recognition, and recorder reads that queue for one turn inside one budget."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import (
    FetchHistory,
    FetchStatistics,
    HouseService,
    InvalidValueError,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
    ServiceCall,
)
from haso_house.ports import HaRequestTimeoutError
from haso_house.testing import KITCHEN_SPEAKER_DEVICE, Elm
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


async def test_reads_queued_behind_a_dead_recorder_fail_in_three_seconds_and_are_never_sent() -> (
    None
):
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    reads = [asyncio.ensure_future(rig.voice.history(window)) for _ in range(3)]

    await rig.clock.advance(2.9)
    assert not [read for read in reads if read.done()]
    await rig.clock.advance(0.1)

    for read in reads:
        assert read.done(), "the budget covers the wait for a turn, not only the read"
        with pytest.raises(HaRequestTimeoutError):
            await read
    assert len(rig.link.asked) == 1, "a read whose time ran out in the queue adds nothing to it"

    rig.link.release(FetchHistory)
    assert len(await rig.voice.history(window)) == 1, "and the turn is free again afterwards"


async def test_a_read_that_waited_for_its_turn_gets_only_what_is_left_of_its_budget() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    first = asyncio.ensure_future(rig.voice.history(window))
    await rig.clock.advance(1)
    second = asyncio.ensure_future(rig.voice.history(window))

    await rig.clock.advance(2)
    assert first.done(), "the first read ran out of time and gave its turn up"
    assert not second.done()
    assert rig.link.timeouts == [3.0, 1.0], "the second read spent two of its three seconds queued"
    await rig.clock.advance(1)

    for read in (first, second):
        assert read.done()
        with pytest.raises(HaRequestTimeoutError):
            await read


async def test_a_cancelled_reader_gives_its_turn_up() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    abandoned = asyncio.ensure_future(rig.voice.history(window))
    waiting = asyncio.ensure_future(rig.voice.history(window))
    await rig.clock.settle()

    abandoned.cancel()
    await rig.clock.settle()
    assert abandoned.cancelled()
    assert len(rig.link.asked) == 2, "the waiting read got the turn"

    rig.link.release(FetchHistory)
    assert len(await waiting) == 1


async def test_a_reader_cancelled_while_queued_leaves_the_queue_as_it_was() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    holder = asyncio.ensure_future(rig.voice.history(window))
    impatient = asyncio.ensure_future(rig.voice.history(window))
    patient = asyncio.ensure_future(rig.voice.history(window))
    await rig.clock.settle()

    impatient.cancel()
    await rig.clock.settle()
    assert impatient.cancelled()
    assert len(rig.link.asked) == 1, "leaving the queue sends nothing"

    rig.link.release(FetchHistory)
    assert len(await holder) == 1
    assert len(await patient) == 1
    assert len(rig.link.asked) == 2


async def test_recognition_and_actuation_do_not_queue_behind_a_slow_recorder() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    slow = asyncio.ensure_future(rig.voice.history(last_hour(rig.clock, Elm.kitchen_temperature)))
    await rig.clock.settle()

    assert not (await rig.voice.recognise("hello", "en-GB")).matched
    await rig.voice.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,)))
    assert rig.state(Elm.kitchen_ceiling) == "on"

    rig.link.release(FetchHistory)
    await slow

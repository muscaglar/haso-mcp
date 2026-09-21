"""Voice reads: recognition, and recorder reads that queue for one turn inside one budget."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import (
    AuditedTargets,
    FetchHistory,
    FetchStatistics,
    HaRequest,
    HouseService,
    InvalidValueError,
    NeverRules,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
    ServiceCall,
)
from haso_house.ha import VoiceHa
from haso_house.ports import Clock, HaLink, HaRequestFailedError, HaRequestTimeoutError
from haso_house.testing import KITCHEN_SPEAKER_DEVICE, Elm, FakeHaLink, FakeHouse, elm_policy
from tests.ha_facades.voice_rig import VoiceRig, last_hour, voice_rig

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


def _voice_over(link: HaLink, rig: VoiceRig, *, clock: Clock) -> VoiceHa:
    never, audited = NeverRules.with_additions(), AuditedTargets.of(elm_policy())
    return VoiceHa(link, rig.view, never, audited, rig.telemetry, clock=clock)


async def test_two_concurrent_history_reads_never_overlap() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    first = asyncio.ensure_future(rig.voice.history(window))
    second = asyncio.ensure_future(rig.voice.history(window))

    await rig.clock.settle()
    assert len(rig.link.asked) == 1, "the second read waits for its turn"

    rig.link.release(FetchHistory)
    assert len(await first) == 1
    assert len(await second) == 1
    assert len(rig.link.asked) == 2


async def test_a_statistics_read_waits_for_a_history_read_too() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    history = asyncio.ensure_future(rig.voice.history(window))
    statistics = asyncio.ensure_future(rig.voice.statistics(window))

    await rig.clock.settle()
    assert rig.link.asked == [FetchHistory(window)]

    rig.link.release(FetchHistory)
    await history
    await statistics
    assert rig.link.asked == [FetchHistory(window), FetchStatistics(window)]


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


async def test_a_failed_read_gives_its_turn_up_and_the_error_reaches_the_caller() -> None:
    rig = voice_rig()
    rig.link.fail_next(FetchStatistics, HaRequestFailedError("unknown_error"))
    window = last_hour(rig.clock, Elm.kitchen_temperature)

    with pytest.raises(HaRequestFailedError) as failed:
        await rig.voice.statistics(window)

    assert failed.value.code == "unknown_error"
    assert (await rig.voice.statistics(window))[0].mean == 20.5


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


async def test_a_turn_that_comes_with_a_moment_of_the_budget_left_is_not_used() -> None:
    rig = voice_rig()
    rig.link.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    first = asyncio.ensure_future(rig.voice.history(window))
    await rig.clock.advance(0.1)
    just_behind = asyncio.ensure_future(rig.voice.history(window))

    await rig.clock.advance(2.9)

    for read in (first, just_behind):
        assert read.done(), "the first ran out of time; the second had a tenth of a second left"
        with pytest.raises(HaRequestTimeoutError):
            await read
    assert len(rig.link.asked) == 1, "a query with a moment to live helps nobody"


async def test_a_budget_shorter_than_a_useful_read_still_reads_when_nothing_is_queued() -> None:
    rig = voice_rig()
    never, audited = NeverRules.with_additions(), AuditedTargets.of(elm_policy())
    hurried = VoiceHa(
        rig.link, rig.view, never, audited, rig.telemetry, read_timeout_s=0.1, clock=rig.clock
    )

    assert len(await hurried.history(last_hour(rig.clock, Elm.kitchen_temperature))) == 1
    assert rig.link.timeouts == [0.1]


class _WatchedLink(FakeHaLink):
    """A fake link that notes how each request ENDED, as the real link's telemetry does."""

    def __init__(self, house: FakeHouse, clock: Clock) -> None:
        super().__init__(house, clock)
        self.endings: list[str] = []

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        try:
            reply = await super().ask(request, timeout_s=timeout_s)
        except asyncio.CancelledError:
            self.endings.append("cancelled")
            raise
        except HaRequestTimeoutError:
            self.endings.append("timed_out")
            raise
        self.endings.append("answered")
        return reply


async def test_it_is_the_link_that_times_a_read_out_so_the_link_can_report_it() -> None:
    # The real link counts a timeout only when its OWN timer ends the request; a request the
    # caller cancels is counted as nothing. So the facade must never beat the link to it, or a
    # recorder that stopped answering would disappear from the link's telemetry.
    rig = voice_rig()
    watched = _WatchedLink(rig.house, rig.clock)
    voice = _voice_over(watched, rig, clock=rig.clock)
    watched.hold(FetchHistory)
    window = last_hour(rig.clock, Elm.kitchen_temperature)
    reads = [asyncio.ensure_future(voice.history(window)) for _ in range(2)]

    await rig.clock.advance(3)

    assert [read.done() for read in reads] == [True, True]
    assert watched.endings == ["timed_out"]
    for read in reads:
        with pytest.raises(HaRequestTimeoutError):
            await read

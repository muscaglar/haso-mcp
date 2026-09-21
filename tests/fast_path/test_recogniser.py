"""The recogniser asks what a sentence WOULD do, and asks nothing else of the house."""

from __future__ import annotations

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import RecogniseSentence
from haso_house.domain.recognition import RecognitionSource
from haso_house.fast_path.recogniser import MAX_FAST_PATH_WORDS
from haso_house.ports.ha_link import HaRequestFailedError, HouseUnavailableError
from haso_house.testing.elm_cottage import KITCHEN_SPEAKER_DEVICE, Elm
from tests.fast_path.rig import LANGUAGE, THIRTEEN_WORDS, TWELVE_WORDS, build_rig, heard


def test_the_word_limit_is_twelve() -> None:
    assert MAX_FAST_PATH_WORDS == 12
    assert len(TWELVE_WORDS.split()) == 12
    assert len(THIRTEEN_WORDS.split()) == 13


@pytest.mark.parametrize("language", ["nl", "de-DE", LANGUAGE])
async def test_it_passes_the_sentence_the_language_and_the_device_to_the_house(
    language: str,
) -> None:
    rig = build_rig()
    lights_on = heard("HassTurnOn", Elm.kitchen_ceiling, domain="light")
    rig.teach("turn on the lights", lights_on, area_less=True)

    reading = await rig.recogniser.recognise("turn on the lights", language, KITCHEN_SPEAKER_DEVICE)

    assert reading == lights_on
    assert rig.link.asked == [
        RecogniseSentence("turn on the lights", language, KITCHEN_SPEAKER_DEVICE)
    ]


async def test_without_a_device_an_area_less_sentence_matches_nothing() -> None:
    rig = build_rig()
    rig.teach("turn on the lights", heard("HassTurnOn", Elm.kitchen_ceiling), area_less=True)

    reading = await rig.recogniser.recognise("turn on the lights", LANGUAGE, None)

    assert reading.source is RecognitionSource.NONE
    assert rig.link.asked == [RecogniseSentence("turn on the lights", LANGUAGE, None)]


async def test_a_sentence_of_more_than_twelve_words_is_not_even_asked_about() -> None:
    rig = build_rig()
    rig.teach(THIRTEEN_WORDS, heard("HassTurnOn", Elm.kitchen_ceiling))

    reading = await rig.recogniser.recognise(THIRTEEN_WORDS, LANGUAGE, None)

    assert reading.source is RecognitionSource.NONE
    assert not reading.matched
    assert rig.link.asked == []


async def test_a_sentence_of_exactly_twelve_words_is_still_recognised() -> None:
    rig = build_rig()
    rig.teach(TWELVE_WORDS, heard("HassTurnOn", Elm.kitchen_ceiling))

    reading = await rig.recogniser.recognise(TWELVE_WORDS, LANGUAGE, None)

    assert reading.matched
    assert len(rig.link.asked) == 1


async def test_words_are_counted_whatever_the_white_space_between_them() -> None:
    rig = build_rig()
    spaced_out = "  turn   on\tthe  kitchen \n ceiling   light  "
    rig.teach(spaced_out, heard("HassTurnOn", Elm.kitchen_ceiling))

    assert (await rig.recogniser.recognise(spaced_out, LANGUAGE, None)).matched


async def test_it_only_ever_asks_for_recognition_and_nothing_is_carried_out() -> None:
    rig = build_rig()
    rig.teach("kitchen ceiling on", heard("HassTurnOn", Elm.kitchen_ceiling))
    before = rig.link.house.states()

    await rig.recogniser.recognise("kitchen ceiling on", LANGUAGE, None)
    await rig.recogniser.recognise("something nobody taught the house", LANGUAGE, None)

    assert {type(request) for request in rig.link.asked} == {RecogniseSentence}
    assert rig.link.service_calls == ()
    assert rig.link.house.states() == before


async def test_house_errors_rise_unchanged() -> None:
    rig = build_rig()
    refusal = HaRequestFailedError("unknown_error")
    rig.link.fail_next(RecogniseSentence, refusal)

    with pytest.raises(HaRequestFailedError) as raised:
        await rig.recogniser.recognise("kitchen ceiling on", LANGUAGE, None)
    assert raised.value is refusal

    rig.link.disconnect()
    with pytest.raises(HouseUnavailableError):
        await rig.recogniser.recognise("kitchen ceiling on", LANGUAGE, None)


async def test_an_empty_sentence_is_refused_by_the_request_itself() -> None:
    rig = build_rig()

    with pytest.raises(InvalidValueError):
        await rig.recogniser.recognise("   ", LANGUAGE, None)


async def test_it_writes_no_telemetry_of_its_own() -> None:
    rig = build_rig()
    rig.teach("kitchen ceiling on", heard("HassTurnOn", Elm.kitchen_ceiling))

    await rig.recogniser.recognise("kitchen ceiling on", LANGUAGE, None)
    await rig.recogniser.recognise(THIRTEEN_WORDS, LANGUAGE, None)

    assert rig.telemetry.events == []
    assert rig.telemetry.spans == []
    assert rig.telemetry.metrics == []

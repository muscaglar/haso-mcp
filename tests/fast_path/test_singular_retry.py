"""The one second question: an English sentence Home Assistant did not recognise is asked again with
its words made singular, because Home Assistant knows a name only as it is written."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    EntityId,
    ReasonCode,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
)
from haso_house.fast_path import FastPathPlanner
from haso_house.ports import FastPathOutcome, FastPathRetry, HaRequestFailedError, LogEvent
from haso_house.testing import (
    Elm,
    RecordingTelemetry,
    kitchen_node,
    lounge_node,
    make_entity,
    voice_client,
)
from tests.fast_path.rig import LANGUAGE, Rig, build_rig, entity_ids, heard, missed, planned

PLURAL = "Turn off the Lounge Lamps, please"
SINGULAR = "Turn off the Lounge Lamp, please"
NEVER_TAUGHT = "turn on the reading lights"
STUDY_DESK = EntityId("light.study_desk")


def _texts(rig: Rig) -> list[str]:
    return [request.text for request in rig.link.asked if isinstance(request, RecogniseSentence)]


def _retry(rig: Rig) -> object:
    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    return line.fields["retry"]


async def test_a_plural_name_is_recognised_when_asked_again_in_the_singular() -> None:
    rig = build_rig()
    rig.teach(SINGULAR, heard("HassTurnOff", Elm.lounge_lamp))

    plan = planned(await rig.plan(PLURAL, lounge_node()))

    assert entity_ids(plan) == [Elm.lounge_lamp]
    assert _texts(rig) == [PLURAL, SINGULAR], "letter case and punctuation kept, asked once more"
    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert (line.fields["outcome"], line.fields["source"], line.fields["intent"]) == (
        FastPathOutcome.PLANNED,
        RecognitionSource.BUILTIN,
        "HassTurnOff",
    ), "the line tells of the answer that was planned from"
    assert line.fields["retry"] is FastPathRetry.USED


async def test_the_second_answer_is_judged_as_any_answer_is() -> None:
    rig = build_rig()
    rig.teach("unlock the front door", heard("HassTurnOff", Elm.front_door))

    miss = missed(await rig.plan("unlock the front doors"))

    assert miss.reason is ReasonCode.NO_MATCH, (
        "a lock is no target of the fast path, said either way"
    )
    assert _retry(rig) is FastPathRetry.USED


async def test_a_retry_that_misses_again_keeps_the_first_miss() -> None:
    rig = build_rig()

    miss = missed(await rig.plan(NEVER_TAUGHT))

    assert miss.reason is ReasonCode.NOT_RECOGNISED
    assert _texts(rig) == [NEVER_TAUGHT, "turn on the reading light"]
    assert _retry(rig) is FastPathRetry.MISSED


async def test_a_trigger_heard_on_the_retry_is_not_used() -> None:
    rig = build_rig()
    rig.teach("turn on the reading light", Recognition(RecognitionSource.TRIGGER, "automation"))

    miss = missed(await rig.plan(NEVER_TAUGHT))

    assert miss.reason is ReasonCode.NOT_RECOGNISED, "the first miss stands"
    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert (line.fields["source"], line.fields["retry"]) == (
        RecognitionSource.NONE,
        FastPathRetry.MISSED,
    )


async def test_a_recognised_sentence_is_never_asked_again_whatever_was_planned() -> None:
    rig = build_rig()
    rig.teach("turn off the lounge lamps", heard("HassTurnOff", Elm.lounge_lamp))
    rig.teach("unlock the front doors", heard("HassTurnOff", Elm.front_door))

    planned(await rig.plan("turn off the lounge lamps"))
    missed(await rig.plan("unlock the front doors"))

    assert _texts(rig) == ["turn off the lounge lamps", "unlock the front doors"]
    lines = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert [line.fields["retry"] for line in lines] == [FastPathRetry.NOT_ASKED] * 2


async def test_a_trigger_is_never_asked_again() -> None:
    rig = build_rig()
    rig.teach("goodnight lights", Recognition(RecognitionSource.TRIGGER, "automation"))

    miss = missed(await rig.plan("goodnight lights"))

    assert miss.reason is ReasonCode.NOT_ACTIONABLE
    assert _texts(rig) == ["goodnight lights"]
    assert _retry(rig) is FastPathRetry.NOT_ASKED


@pytest.mark.parametrize("language", ["nl", "de-DE", "eng", "fr-CA"])
async def test_only_english_is_asked_again(language: str) -> None:
    rig = build_rig()

    missed(await rig.plan("zet de lamps aan", language=language))

    assert len(rig.link.asked) == 1, "the plural rules are English"
    assert _retry(rig) is FastPathRetry.NOT_ASKED


@pytest.mark.parametrize("language", ["en", "en-GB", "EN-us"])
async def test_every_english_tag_is_asked_again(language: str) -> None:
    rig = build_rig()

    missed(await rig.plan(NEVER_TAUGHT, language=language))

    assert len(rig.link.asked) == 2
    assert _retry(rig) is FastPathRetry.MISSED


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("turn on the kitchen ceiling", id="no plural"),
        pytest.param("what's the status of the glass", id="words that stay"),
        pytest.param("turn on lee's tv2 and the bus", id="apostrophes, digits, short words"),
    ],
)
async def test_a_sentence_with_no_word_to_change_is_not_asked_again(text: str) -> None:
    rig = build_rig()

    missed(await rig.plan(text))

    assert _texts(rig) == [text]
    assert _retry(rig) is FastPathRetry.NOT_ASKED


async def test_an_over_long_sentence_is_asked_nothing_at_all() -> None:
    rig = build_rig()
    text = "please would you kindly turn on all of the big ceiling lights right now"

    missed(await rig.plan(text))

    assert rig.link.asked == []
    assert _retry(rig) is FastPathRetry.NOT_ASKED


async def test_neither_sentence_reaches_the_log() -> None:
    rig = build_rig()
    rig.teach("lumina lamp", heard("HassTurnOn", Elm.lounge_lamp))

    planned(await rig.plan("lumina lamps", lounge_node()))

    recorded = [
        *(value for event in rig.telemetry.events for value in event.fields.values()),
        *(value for span in rig.telemetry.spans for value in span.attributes.values()),
        *(value for metric in rig.telemetry.metrics for value in metric.labels.values()),
    ]
    assert recorded, "the scan does see what was recorded"
    assert not [value for value in recorded if "lum" in str(value).lower()]


class _MissThenFail:
    """A recogniser that does not recognise the first sentence and fails on the second."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        self.asked.append(text)
        if len(self.asked) > 1:
            raise HaRequestFailedError("unknown_error")
        return Recognition(RecognitionSource.NONE)


async def test_a_house_error_on_the_second_question_rises_as_it_is() -> None:
    recogniser = _MissThenFail()
    telemetry = RecordingTelemetry()
    planner = FastPathPlanner(recogniser, telemetry)
    snapshot = build_rig().snapshot()

    with pytest.raises(HaRequestFailedError):
        await planner.plan(NEVER_TAUGHT, LANGUAGE, kitchen_node(), snapshot)

    assert recogniser.asked == [NEVER_TAUGHT, "turn on the reading light"]
    assert telemetry.events == [], "no `fast_path.planned`: nothing was planned or missed"
    assert telemetry.metrics == []


# ---------------------------------------------------------------- what the second answer may not do


def _also_called(rig: Rig, entity_id: EntityId, *aliases: str) -> None:
    entity = rig.snapshot().entities[entity_id]
    rig.link.house.update_entity(replace(entity, aliases=aliases))


async def test_the_singular_never_finds_another_rooms_light_for_a_client_with_no_anchor() -> None:
    rig = build_rig()
    _also_called(rig, Elm.kitchen_ceiling, "Light")
    rig.teach("turn on the light", heard("HassTurnOn", Elm.kitchen_ceiling, name="Light"))

    miss = missed(await rig.plan("turn on the lights", lounge_node()))

    assert miss.reason is ReasonCode.NOT_RECOGNISED, "not the kitchen's light, said in the lounge"
    assert _retry(rig) is FastPathRetry.MISSED


async def test_the_singular_finds_another_room_only_when_the_sentence_names_the_place() -> None:
    rig = build_rig()
    rig.teach("turn off the lounge lamp", heard("HassTurnOff", Elm.lounge_lamp))
    rig.teach(
        "turn off the lamp in the lounge", heard("HassTurnOff", Elm.lounge_lamp, area="lounge")
    )

    missed(await rig.plan("turn off the lounge lamps"))
    plan = planned(await rig.plan("turn off the lamps in the lounge"))

    assert entity_ids(plan) == [Elm.lounge_lamp]
    lines = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert [line.fields["retry"] for line in lines] == [FastPathRetry.MISSED, FastPathRetry.USED]


async def test_a_one_word_plural_is_not_the_one_entity_named_so_beside_others_it_names() -> None:
    rig = build_rig()
    _also_called(rig, Elm.lounge_lamp, "Lamp")
    rig.link.house.add_entity(make_entity("light.lounge_table", area="lounge", name="Table Lamp"))
    rig.teach("turn off the lamp", heard("HassTurnOff", Elm.lounge_lamp, name="Lamp"))

    miss = missed(await rig.plan("turn off the lamps", lounge_node()))

    assert miss.reason is ReasonCode.NOT_RECOGNISED, "the lamps are not only the one called Lamp"
    assert _retry(rig) is FastPathRetry.MISSED


async def test_a_one_word_plural_finds_the_one_entity_named_so_when_nothing_beside_it_is() -> None:
    rig = build_rig()
    _also_called(rig, STUDY_DESK, "Desk")
    rig.teach("turn on the desk", heard("HassTurnOn", STUDY_DESK, name="Desk"))

    plan = planned(await rig.plan("turn on the desks", voice_client("study-node", area="study")))

    assert entity_ids(plan) == [STUDY_DESK]
    assert _retry(rig) is FastPathRetry.USED


async def test_a_name_said_exactly_is_never_asked_again_for_its_singular_sibling() -> None:
    rig = build_rig()
    house = rig.link.house
    house.add_entity(make_entity("light.kitchen_garden", area="kitchen", name="Garden Lights"))
    house.add_entity(make_entity("light.kitchen_garden_lamp", area="kitchen", name="Garden Light"))
    rig.teach(
        "turn on the garden light", heard("HassTurnOn", EntityId("light.kitchen_garden_lamp"))
    )

    miss = missed(await rig.plan("Turn on the Garden Lights!"))

    assert miss.reason is ReasonCode.NOT_RECOGNISED
    assert _texts(rig) == ["Turn on the Garden Lights!"], "Garden Lights exists: no second question"
    assert _retry(rig) is FastPathRetry.NOT_ASKED

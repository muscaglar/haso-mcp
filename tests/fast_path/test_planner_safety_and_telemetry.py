"""What the fast path must never do (execute, judge, swallow a house error, log what was said),
and the one log line, span and count it must write for every sentence."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator

import pytest

from haso_house.domain import (
    EntityId,
    InvalidValueError,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
)
from haso_house.ports import (
    FastPathOutcome,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
    LogEvent,
    LogLevel,
    MetricName,
    SpanName,
)
from haso_house.testing import Elm, RecordingTelemetry, kitchen_node, lounge_node
from tests.fast_path.rig import (
    NOT_SYNCED_YET,
    THIRTEEN_WORDS,
    Rig,
    build_rig,
    heard,
    missed,
    planned,
)

SAID = "lumos"


def _teach_one_of_each(rig: Rig) -> dict[str, FastPathOutcome]:
    rig.teach("kitchen ceiling on", heard("HassTurnOn", Elm.kitchen_ceiling, NOT_SYNCED_YET))
    rig.teach("blinds half way", heard("HassSetPosition", Elm.lounge_blind, position="50"))
    rig.teach("unlock the front door", heard("HassTurnOff", Elm.front_door))
    rig.teach("set a timer", heard("HassStartTimer", minutes="5"))
    rig.teach("goodnight", Recognition(RecognitionSource.TRIGGER, "automation"))
    return {
        "kitchen ceiling on": FastPathOutcome.PLANNED,
        "blinds half way": FastPathOutcome.PLANNED,
        "unlock the front door": FastPathOutcome.NO_MATCH,
        "set a timer": FastPathOutcome.NOT_ACTIONABLE,
        "goodnight": FastPathOutcome.NOT_ACTIONABLE,
        "nobody taught the house this": FastPathOutcome.NOT_RECOGNISED,
        THIRTEEN_WORDS: FastPathOutcome.NOT_RECOGNISED,
    }


def _everything_recorded(telemetry: RecordingTelemetry) -> Iterator[object]:
    for event in telemetry.events:
        yield from event.fields.values()
        yield from event.context.values()
    for span in telemetry.spans:
        yield from span.attributes.values()
        yield from span.context.values()
    for metric in telemetry.metrics:
        yield from metric.labels.values()


# ---------------------------------------------------------------- nothing is executed


async def test_nothing_is_executed_and_the_only_request_is_recognition() -> None:
    rig = build_rig()
    sentences = _teach_one_of_each(rig)
    before = rig.link.house.states()

    for sentence in sentences:
        await rig.plan(sentence)

    assert rig.link.service_calls == ()
    assert rig.link.house.states() == before
    assert {type(request) for request in rig.link.asked} == {RecogniseSentence}
    assert len(rig.link.asked) == len(sentences) - 1, "the long sentence was not even asked about"


async def test_the_planner_applies_no_policy() -> None:
    rig = build_rig()
    door_release = heard("HassTurnOn", Elm.door_release, name="front door release")
    rig.teach("turn on the front door release", door_release)
    rig.teach("bedroom lamp on", heard("HassTurnOn", EntityId("light.bedroom_lamp"), name="lamp"))

    never_tier = planned(await rig.plan("turn on the front door release", kitchen_node()))
    out_of_scope = planned(await rig.plan("bedroom lamp on", lounge_node()))

    assert [e.entity_id for e in never_tier.entities] == [Elm.door_release]
    assert [e.entity_id for e in out_of_scope.entities] == ["light.bedroom_lamp"]
    assert rig.link.service_calls == (), "a plan is only a reading; the policy engine judges it"


# ---------------------------------------------------------------- house errors


async def test_an_empty_sentence_is_refused_by_the_request_itself() -> None:
    rig = build_rig()

    with pytest.raises(InvalidValueError):
        await rig.plan("   ")

    assert rig.link.asked == []
    assert rig.telemetry.events == []


def _refuses(rig: Rig) -> None:
    rig.link.fail_next(RecogniseSentence, HaRequestFailedError("unknown_error"))


def _is_disconnected(rig: Rig) -> None:
    rig.link.disconnect()


def _never_answers(rig: Rig) -> None:
    rig.link.hold(RecogniseSentence)


@pytest.mark.parametrize(
    ("breaks", "error"),
    [
        pytest.param(_refuses, HaRequestFailedError, id="the house refuses"),
        pytest.param(_is_disconnected, HouseUnavailableError, id="the house is disconnected"),
        pytest.param(_never_answers, HaRequestTimeoutError, id="the house never answers"),
    ],
)
async def test_a_house_error_rises_as_it_is_and_is_neither_an_outcome_nor_a_count(
    breaks: Callable[[Rig], None], error: type[Exception]
) -> None:
    # The use case answers `unavailable` from the error's class: a miss here would send the
    # sentence on to the client's model as if the house had simply not understood it.
    rig = build_rig()
    breaks(rig)
    waiting = asyncio.ensure_future(rig.plan("kitchen ceiling on"))

    await rig.clock.advance(5)  # virtual time: only the house that never answers needs any

    with pytest.raises(error) as raised:
        await waiting
    assert type(raised.value) is error, "not wrapped on its way up"
    (span,) = rig.telemetry.spans_named(SpanName.FAST_PATH_PLAN)
    assert (span.finished, span.error_type, span.attributes) == (True, error.__name__, {})
    assert rig.telemetry.events == [], "no `fast_path.planned`: nothing was planned or missed"
    assert rig.telemetry.metrics == []
    rig.link.release(RecogniseSentence)


async def test_a_cancelled_plan_closes_its_span_and_reports_nothing() -> None:
    rig = build_rig()
    rig.link.hold(RecogniseSentence)
    waiting = asyncio.ensure_future(rig.plan("kitchen ceiling on"))
    await rig.clock.settle()

    waiting.cancel()

    with pytest.raises(asyncio.CancelledError):
        await waiting
    (span,) = rig.telemetry.spans_named(SpanName.FAST_PATH_PLAN)
    assert (span.finished, span.error_type) == (True, None)
    assert rig.telemetry.events == []
    assert rig.telemetry.metrics == []
    assert rig.clock.sleepers == 0, "the abandoned wait left nothing asleep on the clock"
    rig.link.release(RecogniseSentence)


# ---------------------------------------------------------------- telemetry


async def test_a_plan_is_logged_counted_and_spanned_with_counts_not_names() -> None:
    rig = build_rig()
    rig.teach("kitchen ceiling on", heard("HassTurnOn", Elm.kitchen_ceiling, NOT_SYNCED_YET))

    await rig.plan("kitchen ceiling on")

    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert line.level is LogLevel.INFO
    assert line.fields == {
        "outcome": FastPathOutcome.PLANNED,
        "source": RecognitionSource.BUILTIN,
        "intent": "HassTurnOn",
        "candidates": 2,
        "kept": 1,
    }
    (span,) = rig.telemetry.spans_named(SpanName.FAST_PATH_PLAN)
    assert span.finished
    assert span.error_type is None
    assert span.attributes == {
        "outcome": FastPathOutcome.PLANNED,
        "source": RecognitionSource.BUILTIN,
    }
    assert rig.telemetry.total(MetricName.FAST_PATH, outcome=FastPathOutcome.PLANNED) == 1
    assert rig.telemetry.total(MetricName.FAST_PATH) == 1


async def test_every_outcome_is_counted_under_its_own_label() -> None:
    rig = build_rig()
    sentences = _teach_one_of_each(rig)

    for sentence in sentences:
        await rig.plan(sentence)

    lines = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    spans = rig.telemetry.spans_named(SpanName.FAST_PATH_PLAN)
    assert [line.fields["outcome"] for line in lines] == list(sentences.values())
    assert [span.attributes["outcome"] for span in spans] == list(sentences.values())
    for outcome in FastPathOutcome:
        expected = list(sentences.values()).count(outcome)
        assert rig.telemetry.total(MetricName.FAST_PATH, outcome=outcome) == expected
    assert rig.telemetry.at_or_above(LogLevel.WARNING) == [], "a miss is ordinary, not a warning"


async def test_a_miss_reports_what_was_matched_and_that_nothing_was_kept() -> None:
    rig = build_rig()
    rig.teach("unlock the front door", heard("HassTurnOff", Elm.front_door))
    rig.teach("goodnight", Recognition(RecognitionSource.TRIGGER, "HassGoodnight"))

    await rig.plan("unlock the front door")
    await rig.plan("goodnight")
    await rig.plan(THIRTEEN_WORDS)

    filtered, trigger, too_long = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert filtered.fields == {
        "outcome": FastPathOutcome.NO_MATCH,
        "source": RecognitionSource.BUILTIN,
        "intent": "HassTurnOff",
        "candidates": 1,
        "kept": 0,
    }
    assert (trigger.fields["source"], trigger.fields["intent"]) == (
        RecognitionSource.TRIGGER,
        None,
    ), "a trigger's name is its owner's wording, however much it looks like a stock intent"
    assert (too_long.fields["source"], too_long.fields["candidates"]) == (
        RecognitionSource.NONE,
        0,
    )


@pytest.mark.parametrize(
    "name",
    [
        "CallGrandmaAtHerFlat",
        "Hass Turn On",
        "Hass-Turn-On",
        "HassT\u00fcrAuf",
        "Hass" + "X" * 61,
        "",
    ],
)
async def test_an_intent_name_the_owner_wrote_is_left_out_of_the_log(name: str) -> None:
    rig = build_rig()
    rig.teach("say the words", heard(name, Elm.kitchen_ceiling))

    missed(await rig.plan("say the words"))

    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert line.fields["intent"] is None, "owner wording has no place in a log field"


@pytest.mark.parametrize("name", ["HassStartTimer", "HassGetState", "Hass" + "X" * 60])
async def test_a_stock_intent_this_table_does_not_plan_is_still_logged_by_name(name: str) -> None:
    rig = build_rig()
    rig.teach("say the words", heard(name))

    missed(await rig.plan("say the words"))

    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert (line.fields["outcome"], line.fields["intent"]) == (FastPathOutcome.NOT_ACTIONABLE, name)


async def test_what_was_said_is_never_logged_nor_a_label_nor_an_attribute() -> None:
    rig = build_rig()
    rig.teach(SAID, heard("HassTurnOn", Elm.kitchen_ceiling, name=SAID))

    with rig.telemetry.bound(request_id="request-1"):
        planned(await rig.plan(SAID))
        missed(await rig.plan(f"{SAID} maxima"))

    recorded = list(_everything_recorded(rig.telemetry))
    assert "request-1" in recorded, "the scan does see what was recorded"
    assert not [value for value in recorded if SAID in str(value).lower()]
    assert not [value for value in recorded if Elm.kitchen_ceiling in str(value)]

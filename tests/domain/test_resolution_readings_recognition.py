from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from haso_house.domain.actions import ActionKind, TargetSelector
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import (
    CallService,
    FetchRegistries,
    FetchStates,
    HaRequest,
    HaRequestKind,
    RecogniseSentence,
)
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import QueryKind, ReadQuery, RecorderWindow
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.recognition import FastPathMiss, FastPathPlan, Recognition, RecognitionSource
from haso_house.domain.resolution import FindRequest, FindResult, Resolution, ResolutionStatus
from haso_house.domain.resources import OUTBOX_URI_PREFIX, ContextDocument
from haso_house.testing.builders import make_entity

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
CEILING = make_entity("light.kitchen_ceiling", area="kitchen")
COUNTER = make_entity("light.kitchen_counter", area="kitchen")


def test_a_resolution_lists_the_ids_of_everything_it_matched() -> None:
    resolution = Resolution(ResolutionStatus.MATCHED, (CEILING, COUNTER))

    assert resolution.entity_ids == ("light.kitchen_ceiling", "light.kitchen_counter")
    assert Resolution(ResolutionStatus.NO_MATCH).entity_ids == ()


@pytest.mark.parametrize("limit", [0, 9, -1])
def test_find_returns_one_to_eight_hits(limit: int) -> None:
    with pytest.raises(InvalidValueError):
        FindRequest(query="lamp", limit=limit)


def test_a_find_result_makes_truncation_explicit() -> None:
    assert FindResult((CEILING,), total=5).truncated
    assert not FindResult((CEILING, COUNTER), total=2).truncated
    assert FindRequest().limit == 8


def test_a_query_takes_at_most_eight_ids_and_a_week_of_history() -> None:
    nine = TargetSelector(entity_ids=tuple(EntityId(f"sensor.s_{n}") for n in range(9)))

    with pytest.raises(InvalidValueError):
        ReadQuery(QueryKind.STATE, nine)
    with pytest.raises(InvalidValueError):
        ReadQuery(QueryKind.MIN_MAX_AVG, TargetSelector(area="kitchen"), period_hours=169)
    with pytest.raises(InvalidValueError):
        ReadQuery(QueryKind.MIN_MAX_AVG, TargetSelector(area="kitchen"), period_hours=0)
    assert ReadQuery(QueryKind.SUMMARY, TargetSelector(area="kitchen")).period_hours == 24


def test_a_recorder_window_needs_entities_and_a_forward_span() -> None:
    ids = (EntityId("sensor.kitchen_temperature"),)

    with pytest.raises(InvalidValueError):
        RecorderWindow((), NOW - timedelta(hours=1), NOW)
    with pytest.raises(InvalidValueError):
        RecorderWindow(ids, NOW, NOW)
    assert RecorderWindow(ids, NOW - timedelta(hours=1), NOW).entity_ids == ids


@pytest.mark.parametrize("rows", [0, 2001])
def test_a_recorder_read_is_capped_whoever_asks(rows: int) -> None:
    ids = (EntityId("sensor.kitchen_temperature"),)

    with pytest.raises(InvalidValueError):
        RecorderWindow(ids, NOW - timedelta(hours=1), NOW, max_rows=rows)
    assert RecorderWindow(ids, NOW - timedelta(hours=1), NOW).max_rows == 500


def test_only_a_built_in_intent_counts_as_a_match() -> None:
    assert Recognition(RecognitionSource.BUILTIN, "HassTurnOn").matched
    assert not Recognition(RecognitionSource.TRIGGER, "automation").matched
    assert not Recognition(RecognitionSource.BUILTIN).matched
    assert not Recognition(RecognitionSource.NONE).matched
    assert dict(Recognition(RecognitionSource.NONE).slots) == {}


def test_a_fast_path_miss_carries_only_a_miss_reason() -> None:
    assert FastPathMiss(ReasonCode.NOT_ACTIONABLE).reason is ReasonCode.NOT_ACTIONABLE
    with pytest.raises(InvalidValueError):
        FastPathMiss(ReasonCode.NEVER_TIER)
    plan = FastPathPlan("HassTurnOn", ActionKind.TURN_ON, (CEILING,))
    assert (plan.intent, plan.value) == ("HassTurnOn", None)


def test_a_plan_with_nothing_to_act_on_is_not_a_plan() -> None:
    with pytest.raises(InvalidValueError):
        FastPathPlan("HassTurnOn", ActionKind.TURN_ON, ())


def test_every_request_type_has_a_distinct_kind() -> None:
    # A slotted dataclass is rebuilt by the decorator, so each class can be listed twice.
    request_types = cast("list[type[HaRequest[object]]]", HaRequest.__subclasses__())
    by_name = {request_type.__name__: request_type.kind for request_type in request_types}

    assert sorted(by_name.values()) == sorted(HaRequestKind), "one request type per kind"
    assert FetchStates() == FetchStates()
    assert FetchRegistries().kind is HaRequestKind.REGISTRIES
    assert CallService.kind is HaRequestKind.ACTUATE


@pytest.mark.parametrize("text", ["", "  ", "x" * 501])
def test_a_sentence_to_recognise_is_real_text_of_bounded_length(text: str) -> None:
    with pytest.raises(InvalidValueError):
        RecogniseSentence(text, "en-GB")
    assert RecogniseSentence("turn on the kitchen lights", "en-GB").kind is HaRequestKind.RECOGNISE
    assert RecogniseSentence("turn on the lights", "en-GB").device_id is None
    assert RecogniseSentence("turn on the lights", "en-GB", "device-1").device_id == "device-1"


def test_the_resource_uris_are_the_documented_ones() -> None:
    assert {document.value for document in ContextDocument} == {
        "house://persona", "house://map/self", "house://quirks",
    }  # fmt: skip
    assert OUTBOX_URI_PREFIX == "house://outbox/"

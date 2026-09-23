from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from haso_house.domain import (
    ActionKind,
    EntityId,
    FastPathMiss,
    FastPathPlan,
    FindRequest,
    HaRequest,
    HaRequestKind,
    HistoryRequest,
    InvalidValueError,
    ListingKind,
    ListingRequest,
    QueryKind,
    ReadQuery,
    ReasonCode,
    Recognition,
    RecognitionSource,
    RecorderWindow,
    TailRequest,
    TargetSelector,
)
from haso_house.testing import make_entity

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
CEILING = make_entity("light.kitchen_ceiling", area="kitchen")


_HOUR_AGO = NOW - timedelta(hours=1)
_SENSOR = (EntityId("sensor.kitchen_temperature"),)
_NINE = tuple(EntityId(f"sensor.s_{number}") for number in range(9))
_KITCHEN = TargetSelector(area="kitchen")

OUT_OF_BOUNDS: dict[str, Callable[[], object]] = {
    "find: no hit": lambda: FindRequest(query="lamp", limit=0),
    "find: nine hits": lambda: FindRequest(query="lamp", limit=9),
    "query: nine ids": lambda: ReadQuery(QueryKind.STATE, TargetSelector(entity_ids=_NINE)),
    "query: over a week": lambda: ReadQuery(QueryKind.MIN_MAX_AVG, _KITCHEN, period_hours=169),
    "query: no time at all": lambda: ReadQuery(QueryKind.MIN_MAX_AVG, _KITCHEN, period_hours=0),
    "recorder: no entity": lambda: RecorderWindow((), _HOUR_AGO, NOW),
    "recorder: an empty span": lambda: RecorderWindow(_SENSOR, NOW, NOW),
    "recorder: a backward span": lambda: RecorderWindow(_SENSOR, NOW, _HOUR_AGO),
    "recorder: no row": lambda: RecorderWindow(_SENSOR, _HOUR_AGO, NOW, max_rows=0),
    "recorder: 2001 rows": lambda: RecorderWindow(_SENSOR, _HOUR_AGO, NOW, max_rows=2001),
    "listing: no row": lambda: ListingRequest(ListingKind.ENTITIES, limit=0),
    "listing: 201 rows": lambda: ListingRequest(ListingKind.ENTITIES, limit=201),
    "tail: no row": lambda: TailRequest(0),
    "tail: 201 rows": lambda: TailRequest(201),
    "history: no entity": lambda: HistoryRequest(()),
    "history: nine entities": lambda: HistoryRequest(_NINE),
    "history: over a week": lambda: HistoryRequest(_NINE[:1], period_hours=169),
}


@pytest.mark.parametrize("case", OUT_OF_BOUNDS)
def test_a_read_that_asks_for_more_than_its_bound_cannot_even_be_built(case: str) -> None:
    # The bounds are what keeps one call from reading a recorder, or a registry, dry.
    with pytest.raises(InvalidValueError):
        OUT_OF_BOUNDS[case]()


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

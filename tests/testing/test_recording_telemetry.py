"""The recording telemetry is strict: a slip against the catalogue fails the test that made it.

One slip per way in (an event, a span at its opening and later, the context, each instrument):
which values fit a declared kind is the catalogue's own business, tested with the ports.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from haso_house.ports import LogEvent, MetricName, SpanName, TelemetryContractError
from haso_house.testing import RecordingTelemetry

type _Slip = Callable[[RecordingTelemetry], object]
_ENTITY: Any = "light.kitchen_ceiling"
_SENTENCE: Any = "open the garage"


def _opening(name: SpanName, **attributes: Any) -> _Slip:
    return lambda telemetry: telemetry.span(name, **attributes).__enter__()


def _setting(name: SpanName, **attributes: Any) -> _Slip:
    def slip(telemetry: RecordingTelemetry) -> None:
        with telemetry.span(name) as span:
            span.set(**attributes)

    return slip


_SLIPS: dict[str, tuple[_Slip, str]] = {
    "event: an undeclared field": (
        lambda t: t.event(LogEvent.POLICY_DECISION, entity_id=_ENTITY),
        "entity_id",
    ),
    "event: a sentence as the reason": (
        lambda t: t.event(LogEvent.CHALLENGE_REFUSED, reason=_SENTENCE),
        "reason",
    ),
    "span: an undeclared attribute at the opening": (
        _opening(SpanName.HA_REQUEST, entity_id=_ENTITY),
        "entity_id",
    ),
    "span: a wrong type set later": (
        _setting(SpanName.EXECUTOR_CALL, service="light.turn_on"),
        "service",
    ),
    "context: an unknown key": (
        lambda t: t.bound(transcript=_SENTENCE).__enter__(),
        "transcript",
    ),
    "metric: an undeclared label": (
        lambda t: t.count(MetricName.IDEMPOTENT_REPLAYS, entity_id=_ENTITY),
        "labels",
    ),
    "metric: an entity id where the label is an enum": (
        lambda t: t.observe(MetricName.TOOL_CALL_DURATION, 0.1, tool=_ENTITY),
        "must be EntryPoint",
    ),
    "metric: a gauge used as a counter": (
        lambda t: t.count(MetricName.HA_LINK_UP),
        "is a gauge",
    ),
}


@pytest.mark.parametrize("slip", _SLIPS)
def test_every_slip_against_the_catalogue_fails_the_test_that_made_it(slip: str) -> None:
    telemetry = RecordingTelemetry()
    make, names = _SLIPS[slip]

    with pytest.raises(TelemetryContractError, match=names):
        make(telemetry)

    assert (telemetry.events, telemetry.metrics) == ([], []), "and nothing of it was recorded"

"""`query` from the recorder: what is asked of it, and what happens when it fails or hangs.

The window is [now - period_hours, now] with at most 500 rows, only entities the caller may read
are ever asked about and never more than 8 of them, and a recorder that fails or hangs is an
`unavailable` answer, not a hang.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from haso_house.domain.actions import TargetSelector
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.ha_requests import FetchHistory, FetchStatistics
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import (
    NumericSummary,
    QueryKind,
    ReadQuery,
    RecorderWindow,
    StateSample,
)
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.ha_link import HaRequestFailedError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import ReadSource
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import ELM_EPOCH
from haso_house.usecases.reads import RECORDER_WAIT_S
from tests.usecases_reads_node.recorders import CannedRecorder, HungRecorder
from tests.usecases_reads_node.rig import (
    READ_TIMEOUT_S,
    ReadRig,
    as_kitchen,
    build_read_rig,
    finish,
)

QUERY = as_kitchen(EntryPoint.QUERY)
PORCH = EntityId("light.hallway_porch")
HOUR = 3600.0


def _about(
    kind: QueryKind, *entity_ids: EntityId, state: str | None = None, hours: int = 24
) -> ReadQuery:
    return ReadQuery(kind, TargetSelector(entity_ids=entity_ids), state=state, period_hours=hours)


async def _ask(rig: ReadRig, query: ReadQuery) -> ToolEnvelope:
    return await rig.service.query(QUERY, query)


@pytest.mark.parametrize(
    ("kind", "request_type"),
    [
        (QueryKind.WHEN_WAS, FetchHistory),
        (QueryKind.HOW_LONG_ON, FetchHistory),
        (QueryKind.MIN_MAX_AVG, FetchStatistics),
    ],
)
async def test_the_window_is_the_period_up_to_now_with_at_most_500_rows(
    kind: QueryKind, request_type: type[FetchHistory | FetchStatistics]
) -> None:
    rig = build_read_rig()
    await rig.clock.advance(HOUR)

    await _ask(rig, _about(kind, PORCH, hours=6))

    (request,) = rig.link.asked
    assert isinstance(request, request_type)
    now = rig.clock.now()
    assert request.window == RecorderWindow((PORCH,), now - timedelta(hours=6), now, max_rows=500)


async def test_the_recorder_is_only_ever_asked_about_what_the_caller_may_read() -> None:
    rig = build_read_rig()
    query = ReadQuery(QueryKind.WHEN_WAS, TargetSelector(area="hallway"), state="on")

    await _ask(rig, query)

    (request,) = rig.link.asked
    assert isinstance(request, FetchHistory)
    assert PORCH in request.window.entity_ids
    assert not set(request.window.entity_ids) & rig.policy.unreadable
    assert Elm.front_door not in request.window.entity_ids


@pytest.mark.parametrize(
    ("kind", "request_type"),
    [
        (QueryKind.WHEN_WAS, FetchHistory),
        (QueryKind.HOW_LONG_ON, FetchHistory),
        (QueryKind.MIN_MAX_AVG, FetchStatistics),
    ],
)
async def test_a_whole_house_question_reaches_the_recorder_for_eight_entities_at_most(
    kind: QueryKind, request_type: type[FetchHistory | FetchStatistics]
) -> None:
    rig = build_read_rig()
    for number in range(300):
        rig.house.add_entity(make_entity(f"sensor.kitchen_probe_{number:03}", area="kitchen"), "1")
    snapshot = rig.sync()
    readable = sorted(set(snapshot.entities) - rig.policy.unreadable)
    assert len(readable) > 300

    envelope = await _ask(rig, ReadQuery(kind, TargetSelector(area="*"), period_hours=168))

    (request,) = rig.link.asked
    assert isinstance(request, request_type)
    assert list(request.window.entity_ids) == readable[:8], (
        "a week of history was asked for every entity in the house, over the ONE connection"
    )
    assert envelope.detail is not None
    assert envelope.detail["truncated"] is True, "the caller is told that the answer was cut"
    rows = envelope.detail["rows"]
    assert isinstance(rows, list)
    assert [row["entity_id"] for row in rows if isinstance(row, dict)] == readable[:8]
    (answered,) = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert answered.fields["entities"] == 8


@pytest.mark.parametrize(("rows", "cut"), [(500, True), (499, False)])
async def test_a_reply_of_exactly_max_rows_is_reported_as_truncated(rows: int, cut: bool) -> None:
    start = ELM_EPOCH - timedelta(hours=24)
    samples = tuple(
        StateSample(PORCH, "on" if number % 2 else "off", start + timedelta(seconds=number))
        for number in range(rows)
    )
    rig = build_read_rig(CannedRecorder(history=samples))

    envelope = await _ask(rig, _about(QueryKind.HOW_LONG_ON, PORCH))

    assert envelope.detail is not None
    assert envelope.detail.get("truncated") is (True if cut else None)
    assert set(envelope.detail) == ({"kind", "rows", "truncated"} if cut else {"kind", "rows"})


async def test_a_full_statistics_reply_is_reported_as_truncated_too() -> None:
    summaries = tuple(NumericSummary(PORCH, 1.0, 2.0, 1.5) for _ in range(500))
    rig = build_read_rig(CannedRecorder(statistics=summaries))

    envelope = await _ask(rig, _about(QueryKind.MIN_MAX_AVG, PORCH))

    assert envelope.detail is not None
    assert envelope.detail["truncated"] is True


@pytest.mark.parametrize(
    ("kind", "request_type"),
    [(QueryKind.WHEN_WAS, FetchHistory), (QueryKind.MIN_MAX_AVG, FetchStatistics)],
)
async def test_a_recorder_timeout_is_answered_history_unavailable(
    kind: QueryKind, request_type: type[FetchHistory | FetchStatistics]
) -> None:
    rig = build_read_rig()
    rig.link.hold(request_type)

    call = asyncio.create_task(_ask(rig, _about(kind, PORCH)))
    await finish(rig.clock, call, READ_TIMEOUT_S)

    envelope = call.result()
    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HISTORY_UNAVAILABLE,
    )
    assert [done.envelope for done in rig.guard.concluded] == [envelope]
    assert rig.telemetry.events_named(LogEvent.READS_ANSWERED) == [], "nothing was answered"


async def test_a_recorder_failure_is_answered_history_unavailable() -> None:
    rig = build_read_rig()
    rig.link.fail_next(FetchStatistics, HaRequestFailedError("unknown_error"))

    envelope = await _ask(rig, _about(QueryKind.MIN_MAX_AVG, Elm.kitchen_temperature))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HISTORY_UNAVAILABLE,
    )
    assert envelope.detail is None
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_a_lost_connection_is_answered_history_unavailable_but_the_mirror_still_answers() -> (
    None
):
    rig = build_read_rig()
    rig.link.disconnect()

    history = await _ask(rig, _about(QueryKind.HOW_LONG_ON, PORCH))
    state = await _ask(rig, _about(QueryKind.STATE, PORCH))

    assert history.reason is ReasonCode.HISTORY_UNAVAILABLE
    assert state.status is EnvelopeStatus.OK


@pytest.mark.parametrize("kind", [QueryKind.HOW_LONG_ON, QueryKind.MIN_MAX_AVG])
async def test_a_recorder_that_never_answers_is_given_up_on_and_cancelled(kind: QueryKind) -> None:
    recorder = HungRecorder()
    rig = build_read_rig(recorder)

    call = asyncio.create_task(_ask(rig, _about(kind, PORCH)))
    await rig.clock.advance(RECORDER_WAIT_S - 0.1)
    assert not call.done()
    await finish(rig.clock, call, 0.1)

    assert call.result().reason is ReasonCode.HISTORY_UNAVAILABLE
    assert recorder.cancelled == 1, "the abandoned read was left running"
    assert rig.clock.sleepers == 0, "a timer was left behind"


async def test_a_caller_that_hangs_up_leaves_no_recorder_read_behind() -> None:
    recorder = HungRecorder()
    rig = build_read_rig(recorder)
    call = asyncio.create_task(_ask(rig, _about(QueryKind.WHEN_WAS, PORCH)))
    await rig.clock.settle()

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert recorder.cancelled == 1
    assert rig.clock.sleepers == 0
    assert rig.guard.concluded == [], "an abandoned call has no conclusion to write"


async def test_recorder_answers_are_logged_with_their_source() -> None:
    rig = build_read_rig()

    await _ask(rig, _about(QueryKind.WHEN_WAS, PORCH))
    await _ask(rig, _about(QueryKind.MIN_MAX_AVG, Elm.kitchen_temperature, PORCH))

    answered = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert [dict(event.fields) for event in answered] == [
        {"kind": QueryKind.WHEN_WAS, "entities": 1, "source": ReadSource.HISTORY},
        {"kind": QueryKind.MIN_MAX_AVG, "entities": 2, "source": ReadSource.STATISTICS},
    ]

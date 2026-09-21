"""Every operator read is admitted, concluded exactly once, and reported as counts only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from haso_house.domain.diagnostics import HistoryRequest, ListingKind, ListingRequest, TailRequest
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.testing.elm_cottage import Elm
from tests.usecases_operator.rig import CAMERA, HEX_TOKEN, PORCH, Bench, bench, wire_text

type Call = Callable[[Bench, EntryPoint], Awaitable[ToolEnvelope]]

CALLS: dict[EntryPoint, Call] = {
    EntryPoint.REGISTRY_LIST: lambda rig, tool: rig.operator.registry_list(
        rig.ctx(tool), ListingRequest(ListingKind.ENTITIES, limit=200)
    ),
    EntryPoint.ENTITY_GET: lambda rig, tool: rig.operator.entity_get(rig.ctx(tool), CAMERA),
    EntryPoint.HISTORY: lambda rig, tool: rig.operator.history(
        rig.ctx(tool), HistoryRequest((PORCH, CAMERA))
    ),
    EntryPoint.LOGBOOK: lambda rig, tool: rig.operator.logbook(
        rig.ctx(tool), HistoryRequest((PORCH, CAMERA))
    ),
    EntryPoint.SYSTEM_LOG: lambda rig, tool: rig.operator.system_log(rig.ctx(tool), TailRequest()),
    EntryPoint.AUDIT_TAIL: lambda rig, tool: rig.operator.audit_tail(rig.ctx(tool), TailRequest()),
}
"""One ordinary call of each of the six tools."""

every_tool = pytest.mark.parametrize("tool", list(CALLS), ids=lambda tool: tool.value)


@every_tool
async def test_a_read_is_admitted_with_a_charge_and_concluded_exactly_once(
    tool: EntryPoint,
) -> None:
    rig = bench()

    answer = await CALLS[tool](rig, tool)

    assert answer.status is EnvelopeStatus.OK
    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [(tool, True)]
    (conclusion,) = rig.guard.concluded
    assert (conclusion.ctx.tool, conclusion.envelope) == (tool, answer)
    assert (conclusion.tainted, conclusion.text) == (None, None)


@every_tool
async def test_a_read_is_accounted_for_as_the_tool_it_is_whatever_the_adapter_said(
    tool: EntryPoint,
) -> None:
    rig = bench()

    await CALLS[tool](rig, EntryPoint.ACT)

    assert [ctx.tool for ctx, _ in rig.guard.admitted] == [tool]
    assert [conclusion.ctx.tool for conclusion in rig.guard.concluded] == [tool]


@every_tool
async def test_a_refused_call_reads_nothing_and_is_still_concluded(tool: EntryPoint) -> None:
    rig = bench()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2})

    answer = await CALLS[tool](rig, tool)

    assert answer is rig.guard.refusal
    assert [conclusion.envelope for conclusion in rig.guard.concluded] == [answer]
    assert rig.link.asked == []
    assert rig.view.taken == 0
    assert rig.telemetry.events == []


@every_tool
async def test_no_secret_leaves_through_any_tool(tool: EntryPoint) -> None:
    rig = bench()
    rig.house.recorder.log_problem(rig.clock.now(), "core.py", f"bad webhook {HEX_TOKEN}")

    answer = await CALLS[tool](rig, tool)

    assert HEX_TOKEN not in wire_text(answer)


@every_tool
async def test_nothing_is_written_by_a_read(tool: EntryPoint) -> None:
    rig = bench()

    await CALLS[tool](rig, tool)

    assert rig.audit.records == []
    assert rig.link.service_calls == ()


async def test_a_served_read_is_logged_as_rows_and_redactions_and_nothing_else() -> None:
    rig = bench()

    await rig.operator.entity_get(rig.ctx(EntryPoint.ENTITY_GET), CAMERA)

    (logged,) = rig.telemetry.events_named(LogEvent.OPERATOR_READ)
    assert logged.level is LogLevel.INFO
    # Four attributes were dropped: the token, the picture, the webhook id and the unknown one.
    assert logged.fields == {"rows": 1, "redacted": 4}


async def test_third_party_text_is_never_logged() -> None:
    rig = bench()
    rig.house.recorder.log_problem(rig.clock.now(), "core.py", f"bad webhook {HEX_TOKEN}")

    await rig.operator.system_log(rig.ctx(EntryPoint.SYSTEM_LOG), TailRequest())
    await rig.operator.entity_get(rig.ctx(EntryPoint.ENTITY_GET), Elm.kitchen_speaker)

    assert [event.fields for event in rig.telemetry.events] == [
        {"rows": 1, "redacted": 1},
        {"rows": 1, "redacted": 0},
    ]
    assert rig.telemetry.spans == []
    assert rig.telemetry.metrics == []


async def test_a_read_that_could_not_be_served_is_not_reported_as_one() -> None:
    rig = bench(synced=False)
    rig.link.disconnect()

    await rig.operator.entity_get(rig.ctx(EntryPoint.ENTITY_GET), CAMERA)
    await rig.operator.history(rig.ctx(EntryPoint.HISTORY), HistoryRequest((PORCH,)))

    assert rig.telemetry.events == []
    assert [conclusion.envelope.reason for conclusion in rig.guard.concluded] == [
        ReasonCode.HOUSE_NOT_SYNCED,
        ReasonCode.HOUSE_UNAVAILABLE,
    ]

"""Every operator read is admitted, concluded exactly once, and reported as counts only.

Then what the services cannot do at all: nothing that acts, approves or writes is within their
reach. At the end, fairness: a long reply is shaped a batch at a time, because the event loop
belongs to every client. Masking two thousand logbook lines is work no time limit can interrupt,
so the shaping gives way between batches, and that is also where it can be stopped.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import pytest

from haso_house.domain import (
    EntryPoint,
    EnvelopeStatus,
    HistoryRequest,
    ListingKind,
    ListingRequest,
    ReasonCode,
    TailRequest,
    ToolEnvelope,
)
from haso_house.ports import LogEvent, LogLevel
from haso_house.testing import ELM_EPOCH, Elm, make_state
from haso_house.usecases import ExplainService, OperatorService, redaction
from haso_house.usecases.operator import SHAPING_BATCH
from tests.meta.source_scan import called_attributes, referenced_names
from tests.usecases_operator.rig import CAMERA, HEX_TOKEN, PORCH, Bench, bench, rows_of, wire_text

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


def test_nothing_that_could_act_approve_or_write_is_named_or_called_where_the_services_live() -> (
    None
):
    # "Unable to act" is a property of the object graph: both services are built from ports that
    # read or describe. A collaborator of another kind has to be NAMED in the module that holds
    # the service before it can be a constructor's type, so the source is where it shows first.
    able_to_act = {
        "ActionRunner", "ChallengeLedger", "ServiceCaller", "PolicyDecider", "ApprovedAction",
        "ApprovalMinter", "ApprovalSeal", "ActuationRef", "ServiceCall", "RateLimiter",
        "TaintLedger", "OutboxStore", "AnnouncementQueue",
    }  # fmt: skip
    writing = {"record", "call_service", "execute", "evaluate", "issue", "consume", "put",
               "discard", "enqueue", "taint_sessions_of", "try_mint"}  # fmt: skip
    homes = {OperatorService.__module__, ExplainService.__module__, redaction.__name__}

    for home in sorted(homes):
        source = Path(sys.modules[home].__file__ or "").read_text(encoding="utf-8")
        assert not able_to_act & set(referenced_names(source)), home
        assert not writing & set(called_attributes(source)), home


async def test_a_served_read_is_logged_as_rows_and_redactions_and_nothing_else() -> None:
    rig = bench()

    await rig.operator.entity_get(rig.ctx(EntryPoint.ENTITY_GET), CAMERA)

    (logged,) = rig.telemetry.events_named(LogEvent.OPERATOR_READ)
    assert logged.level is LogLevel.INFO
    # Four attributes were dropped: the token, the picture, the webhook id and the unknown one.
    assert logged.fields == {"rows": 1, "redacted": 4, "transcripts": False}


async def test_third_party_text_is_never_logged() -> None:
    rig = bench()
    rig.house.recorder.log_problem(rig.clock.now(), "core.py", f"bad webhook {HEX_TOKEN}")

    await rig.operator.system_log(rig.ctx(EntryPoint.SYSTEM_LOG), TailRequest())
    await rig.operator.entity_get(rig.ctx(EntryPoint.ENTITY_GET), Elm.kitchen_speaker)

    assert [event.fields for event in rig.telemetry.events] == [
        {"rows": 1, "redacted": 1, "transcripts": False},
        {"rows": 1, "redacted": 0, "transcripts": False},
    ]
    assert rig.telemetry.spans == []
    assert rig.telemetry.metrics == []


async def test_a_read_that_could_not_be_served_is_not_reported_as_one() -> None:
    rig = bench(synced=False)
    rig.link.disconnect()

    await rig.operator.entity_get(rig.ctx(EntryPoint.ENTITY_GET), CAMERA)
    await rig.operator.system_log(rig.ctx(EntryPoint.SYSTEM_LOG), TailRequest())

    assert rig.telemetry.events == []
    assert [conclusion.envelope.reason for conclusion in rig.guard.concluded] == [
        ReasonCode.HOUSE_NOT_SYNCED,
        ReasonCode.HOUSE_UNAVAILABLE,
    ]


ROWS = 2000


def _with_a_long_past() -> Bench:
    rig = bench()
    for second in range(ROWS):
        at = ELM_EPOCH - timedelta(seconds=second + 1)
        rig.house.recorder.remember(make_state(PORCH, "on" if second % 2 else "off", at))
    return rig


class OtherWork:
    """Stands for everything else the server does: it counts the turns the event loop gives it."""

    def __init__(self, rig: Bench) -> None:
        self._clock = rig.clock
        self.turns = 0

    async def run(self, turns: int | None = None) -> None:
        """Take `turns` turns of the event loop, or go on until cancelled."""
        while turns is None or self.turns < turns:
            self.turns += 1
            await self._clock.sleep(0)


@pytest.mark.parametrize("tool", ["history", "logbook"])
async def test_other_work_gets_a_turn_after_every_batch_of_a_long_reply(tool: str) -> None:
    rig = _with_a_long_past()
    others = OtherWork(rig)
    working = asyncio.ensure_future(others.run())

    answer = await getattr(rig.operator, tool)(rig.ctx(EntryPoint(tool)), HistoryRequest((PORCH,)))
    working.cancel()
    await asyncio.gather(working, return_exceptions=True)

    assert len(rows_of(answer)) == ROWS
    assert others.turns >= ROWS // SHAPING_BATCH - 1


async def test_a_caller_that_hangs_up_stops_a_long_reply_halfway() -> None:
    rig = _with_a_long_past()
    call = asyncio.ensure_future(
        rig.operator.logbook(rig.ctx(EntryPoint.LOGBOOK), HistoryRequest((PORCH,)))
    )

    await OtherWork(rig).run(turns=10)
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)

    assert call.cancelled()
    assert rig.guard.concluded == []
    assert rig.telemetry.events == []
    assert rig.clock.sleepers == 0

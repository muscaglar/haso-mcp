"""The operator mount: seven read-only tools, the same rules, and nothing that could act."""

from __future__ import annotations

import contextlib
import logging
from typing import get_type_hints

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from haso_house.domain.diagnostics import (
    ExplainRequest,
    HistoryRequest,
    ListingRequest,
    TailRequest,
)
from haso_house.domain.entry_points import EntryPoint, Mount, tools_of
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TurnClaims
from haso_house.ports.admission import CallGuard
from haso_house.ports.application import ExplainUseCase, OperatorUseCase
from haso_house.ports.client_state import ClientDirectory
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import operator_client
from haso_house.testing.elm_cottage import LAPTOP_KEY
from haso_mcp.operator_server import CRASH_TEXT, OperatorServices
from tests.mcp_servers.harness import VALID, Mounts, as_client, handle

OPERATOR_REQUESTS: dict[EntryPoint, type] = {
    EntryPoint.REGISTRY_LIST: ListingRequest,
    EntryPoint.ENTITY_GET: str,
    EntryPoint.HISTORY: HistoryRequest,
    EntryPoint.LOGBOOK: HistoryRequest,
    EntryPoint.SYSTEM_LOG: TailRequest,
    EntryPoint.AUDIT_TAIL: TailRequest,
    EntryPoint.POLICY_EXPLAIN: ExplainRequest,
}
MARKER = "zzMARKERzz"


def test_every_operator_tool_has_a_case_in_this_file() -> None:
    assert list(OPERATOR_REQUESTS) == [spec.name for spec in tools_of(Mount.OPERATOR)]


@pytest.mark.parametrize("tool", list(OPERATOR_REQUESTS))
async def test_every_operator_tool_reaches_its_use_case_with_a_parsed_domain_request(
    tool: EntryPoint,
) -> None:
    answer = ToolEnvelope.ok(detail={"rows": [], "total": 0, "truncated": False})
    mounts = Mounts()
    mounts.script.replies[tool.value] = answer

    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as client:
        result = await client.call_tool(tool.value, VALID[tool])

    asked = mounts.script.only
    assert asked.method == tool.value
    assert type(asked.request) is OPERATOR_REQUESTS[tool]
    assert (asked.ctx.tool, asked.ctx.client) == (tool, operator_client("laptop"))
    assert asked.ctx.claims == TurnClaims.untrusted(), "an operator call is outside any turn"
    assert result.is_error is False
    assert result.structured_content == answer.to_wire()
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": answer.status, "reason": None}
    assert span.context == {
        "request_id": "request-1",
        "client_id": "laptop",
        "client_kind": "operator",
        "tool": tool.value,
    }


async def test_a_broken_operator_call_is_admitted_concluded_and_refused_without_an_echo() -> None:
    invalid = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
    mounts = Mounts()
    await mounts.clock.advance(90)

    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as client:
        result = await client.call_tool("history", {"entity_ids": [MARKER]})

    assert result.is_error is False
    assert result.structured_content == invalid.to_wire()
    assert MARKER not in result.model_dump_json() + repr(mounts.telemetry)
    assert [charged for _, charged in mounts.guard.admitted] == [True]
    assert [done.envelope for done in mounts.guard.concluded] == [invalid]
    assert mounts.guard.started == [90.0], "timed from the moment the call came in"
    assert mounts.script.asked == []


async def test_the_history_of_a_person_is_refused_before_any_use_case_sees_it() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as client:
        result = await client.call_tool("history", {"entity_ids": ["person.resident"]})

    assert result.structured_content["reason"] == "invalid_arguments"
    assert mounts.script.asked == []


async def test_when_admission_refuses_a_broken_operator_call_that_refusal_is_the_answer() -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 1.0})
    mounts = Mounts()
    mounts.guard.refusal = limited

    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as client:
        result = await client.call_tool("audit_tail", {"limit": 0})

    assert result.structured_content == limited.to_wire()


async def test_an_operator_use_case_that_raises_is_an_error_that_says_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    mounts = Mounts()
    mounts.script.replies["system_log"] = RuntimeError("the garage code is zz4711zz")

    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as client:
        result = await client.call_tool("system_log", {})

    assert result.is_error is True and result.structured_content is None
    assert [block.model_dump()["text"] for block in result.content] == [CRASH_TEXT]
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert event.fields == {"error_type": "RuntimeError"}
    assert "zz4711zz" not in result.model_dump_json() + repr(mounts.telemetry) + caplog.text


@pytest.mark.parametrize("identity", [None, "kitchen-node", "house-automations", "nobody"])
async def test_without_an_operators_identity_there_are_no_tools(identity: str | None) -> None:
    mounts = Mounts()
    call = types.CallToolRequestParams(name="audit_tail", arguments={})

    with as_client(identity) if identity else contextlib.nullcontext():
        listing = await handle(mounts.operator, "tools/list", types.PaginatedRequestParams())
        with pytest.raises(MCPError) as refusal:
            await handle(mounts.operator, "tools/call", call)

    assert listing.tools == []
    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown tool")
    assert mounts.telemetry.total(MetricName.TOOL_DENIALS, mount=Mount.OPERATOR) == 1
    assert mounts.script.asked == []


def test_the_operator_mount_serves_tools_and_nothing_else() -> None:
    mounts = Mounts()
    served = {
        method
        for method in ("resources/list", "resources/read", "subscriptions/listen", "prompts/list")
        if mounts.operator.get_request_handler(method) is not None
    }

    assert served == set()
    assert mounts.operator.get_request_handler("tools/call") is not None


def test_nothing_behind_the_operator_mount_can_act() -> None:
    # The services of this mount are its whole object graph. No actuating port is among them,
    # so no handler here could reach one, whatever a caller sends.
    assert get_type_hints(OperatorServices) == {
        "operator": OperatorUseCase,
        "explain": ExplainUseCase,
        "guard": CallGuard,
        "clients": ClientDirectory,
    }

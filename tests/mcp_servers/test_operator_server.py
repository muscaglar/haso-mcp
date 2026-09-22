"""The operator mount: seven read-only tools, the same rules, and nothing that could act.

What holds on every mount alike is parametrised over the mounts in the file that owns it: a use
case that raises (test_answers.py), a caller without an identity (test_tool_visibility.py).
"""

from __future__ import annotations

import pytest

from haso_house.domain import EntryPoint, Mount, ReasonCode, ToolEnvelope, TurnClaims, tools_of
from haso_house.ports import SpanName
from haso_house.testing import LAPTOP_KEY, operator_client
from tests.mcp_plumbing.documented_calls import PARSERS
from tests.mcp_servers.harness import VALID, Mounts

MARKER = "zzMARKERzz"


@pytest.mark.parametrize("tool", [spec.name for spec in tools_of(Mount.OPERATOR)])
async def test_every_operator_tool_reaches_its_use_case_with_the_request_its_parser_builds(
    tool: EntryPoint,
) -> None:
    answer = ToolEnvelope.ok(detail={"rows": [], "total": 0, "truncated": False})
    mounts = Mounts()
    mounts.script.replies[tool.value] = answer

    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as client:
        result = await client.call_tool(tool.value, VALID[tool])

    asked = mounts.script.only
    assert (asked.method, asked.request) == (tool.value, PARSERS[tool](VALID[tool]))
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
    assert [c.started for c in mounts.guard.concluded] == [90.0], (
        "timed from the moment the call came in"
    )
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


@pytest.mark.parametrize("mount", [Mount.OPERATOR, Mount.HOUSEHOLD])
def test_only_the_voice_mount_serves_anything_but_tools(mount: Mount) -> None:
    server = Mounts().server(mount)
    served = {
        method
        for method in ("resources/list", "resources/read", "subscriptions/listen", "prompts/list")
        if server.get_request_handler(method) is not None
    }

    assert served == set()
    assert server.get_request_handler("tools/call") is not None

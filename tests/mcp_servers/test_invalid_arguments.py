"""Invalid arguments are OURS: an ordinary refusal, charged and audited, that repeats nothing.

The SDK's high-level server would answer a broken argument with an error that quotes the value.
Here the published schema is enforced by this server, after authentication, like any other rule.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain.entry_points import EntryPoint, Mount, tools_of
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, LAPTOP_KEY
from tests.mcp_servers.harness import LIGHT_ON, VALID, Mounts, post

MARKER = "zzMARKERzz"
"""A value no text of this project contains: if it shows up, a client's value was repeated."""

INVALID = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)

BROKEN: dict[str, tuple[str, dict[str, Any] | None]] = {
    "a-value-outside-the-enum": ("act", {**LIGHT_ON, "action": MARKER}),
    "an-unknown-argument": ("act", {**LIGHT_ON, MARKER: True}),
    "a-missing-required-field": ("act", {"action": "turn_on", "idempotency_key": MARKER}),
    "no-arguments-at-all": ("act", None),
    "a-limit": ("find", {"query": MARKER, "limit": 9}),
    "a-wrong-type": ("run_routine", {"routine": [MARKER], "idempotency_key": "turn-8"}),
    "a-blank-sentence": ("handle_utterance", {"text": "   ", "idempotency_key": MARKER}),
    "a-domain-invariant": ("query", {"kind": "state", "entity_ids": [MARKER]}),
}


@pytest.mark.parametrize("case", list(BROKEN))
async def test_a_broken_call_is_answered_as_an_ordinary_refusal_that_repeats_nothing(
    case: str,
) -> None:
    tool, arguments = BROKEN[case]
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool(tool, arguments)

    assert result.is_error is False
    assert result.structured_content == INVALID.to_wire()
    assert MARKER not in result.model_dump_json()
    assert MARKER not in repr(mounts.telemetry)
    assert mounts.script.asked == [], "no use case ran"


KEY_OF = {Mount.VOICE: KITCHEN_NODE_KEY, Mount.OPERATOR: LAPTOP_KEY}
NOT_OBJECTS = [
    *((mount, spec.name, MARKER) for mount in KEY_OF for spec in tools_of(mount)),
    (Mount.VOICE, EntryPoint.ACT, [MARKER]),
    (Mount.VOICE, EntryPoint.ACT, 0),
]
"""Every tool of both mounts (each parser must refuse the stand-in), and the other JSON shapes."""


@pytest.mark.parametrize(("mount", "tool", "arguments"), NOT_OBJECTS)
async def test_arguments_that_are_not_an_object_are_a_broken_call_like_any_other(
    mount: Mount, tool: EntryPoint, arguments: Any
) -> None:
    # The SDK would turn these away itself, for free and unaudited, before any handler ran.
    mounts = Mounts()

    async with mounts.http(mount, KEY_OF[mount]) as http:
        response = await post(http, "tools/call", {"name": tool.value, "arguments": arguments})

    result = response.json()["result"]
    assert (result["isError"], result["structuredContent"]) == (False, INVALID.to_wire())
    assert MARKER not in response.text + repr(mounts.telemetry)
    assert [(ctx.tool, charged) for ctx, charged in mounts.guard.admitted] == [(tool, True)]
    assert [done.envelope for done in mounts.guard.concluded] == [INVALID]
    assert mounts.script.asked == []


async def test_a_malformed_protocol_field_is_the_sdks_own_refusal_and_repeats_nothing() -> None:
    # Known residual: only `arguments` are ours to judge. A request that is not a well-formed
    # `tools/call` never reaches a handler, so it is neither charged nor audited.
    mounts = Mounts()

    async with mounts.http(Mount.VOICE, KITCHEN_NODE_KEY) as http:
        response = await post(
            http, "tools/call", {"name": "act", "arguments": LIGHT_ON, "inputResponses": MARKER}
        )

    assert response.json()["error"] == {
        "code": -32602,
        "message": "Invalid request parameters",
        "data": "",
    }
    assert MARKER not in response.text + repr(mounts.telemetry)
    assert mounts.script.asked == [] and mounts.guard.admitted == []


async def test_a_broken_call_is_first_admitted_so_it_costs_a_token_and_then_concluded() -> None:
    mounts = Mounts()
    await mounts.clock.advance(90)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", {**LIGHT_ON, "action": MARKER})

    ((admitted, charged),) = mounts.guard.admitted
    (concluded,) = mounts.guard.concluded
    assert charged is True
    assert mounts.guard.started == [90.0], "timed from the moment the call came in"
    assert admitted.tool is EntryPoint.ACT
    assert concluded.ctx is admitted
    assert concluded.envelope == INVALID
    assert concluded.text is None, "what a person said is not handed on for a broken call"


async def test_when_admission_refuses_a_broken_call_that_refusal_is_the_answer() -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})
    mounts = Mounts()
    mounts.guard.refusal = limited

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool("act", {**LIGHT_ON, "action": MARKER})

    assert result.structured_content == limited.to_wire()
    assert [done.envelope for done in mounts.guard.concluded] == [limited]
    assert mounts.script.asked == []


async def test_a_broken_call_is_a_refused_tool_call_in_the_trace_and_not_a_crash() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", {**LIGHT_ON, "action": MARKER})

    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": INVALID.status, "reason": INVALID.reason}
    assert span.error_type is None
    assert mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED) == []


@pytest.mark.parametrize(
    ("mount", "tool"), [(Mount.VOICE, EntryPoint.ACT), (Mount.OPERATOR, EntryPoint.HISTORY)]
)
async def test_a_value_error_from_inside_a_use_case_is_a_bug_and_not_the_clients_mistake(
    mount: Mount, tool: EntryPoint
) -> None:
    mounts = Mounts()
    mounts.script.replies[tool.value] = InvalidValueError("a use case built a bad value")

    async with mounts.connect(mount, KEY_OF[mount]) as client:
        result = await client.call_tool(tool.value, VALID[tool])

    assert result.is_error is True
    assert mounts.guard.admitted == [], "this module admits only what reaches no use case"
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert event.fields == {"error_type": "InvalidValueError"}

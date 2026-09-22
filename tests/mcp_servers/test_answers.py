"""Every answer of a tool call: envelopes, invalid arguments, and the one error there is.

Every status is a normal result. Invalid arguments are OURS: an ordinary refusal, charged and
audited, that repeats nothing. Only an exception escaping a use case is an error, and it says
nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import pytest
from mcp import types

from haso_house.domain import (
    EntryPoint,
    EnvelopeStatus,
    InvalidValueError,
    Mount,
    ReasonCode,
    ToolEnvelope,
    tools_of,
)
from haso_house.ports import LogEvent, LogLevel, SpanName
from haso_house.testing import KITCHEN_NODE_KEY
from haso_mcp.auth import CRASH_TEXT
from tests.mcp_servers.harness import KEY_OF, LIGHT_ON, VALID, Mounts, as_client, handle, post

SECRET = "the garage code is zz4711zz"
"""What a careless use case might put into an exception message."""

ENVELOPES = [
    ToolEnvelope.ok(),
    ToolEnvelope.ok(say="Good night.", detail={"routine": "goodnight", "replayed": False}),
    ToolEnvelope.because(
        ReasonCode.SOME_CALLS_FAILED,
        detail={"changed": ["light.kitchen_ceiling"], "failed": ["light.kitchen_counter"]},
    ),
    ToolEnvelope.because(ReasonCode.NEVER_TIER, detail={"blocked": ["lock.front_door"]}),
    ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 1.5}),
    ToolEnvelope.because(ReasonCode.TAINTED_SESSION),
    ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE),
    ToolEnvelope.because(ReasonCode.NO_MATCH),
    ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED),
]


@pytest.mark.parametrize("envelope", ENVELOPES, ids=lambda e: (e.reason or e.status).value)
async def test_every_status_is_a_normal_result_holding_exactly_the_envelope(
    envelope: ToolEnvelope,
) -> None:
    mounts = Mounts()
    mounts.script.replies["act"] = envelope

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool("act", LIGHT_ON)

    assert result.is_error is False
    assert result.structured_content == envelope.to_wire()
    (text,) = result.content
    assert isinstance(text, types.TextContent)
    assert json.loads(text.text) == envelope.to_wire(), "clients that only read text get it too"


@pytest.mark.parametrize("envelope", ENVELOPES, ids=lambda e: (e.reason or e.status).value)
async def test_the_span_of_a_call_carries_its_status_and_reason(envelope: ToolEnvelope) -> None:
    mounts = Mounts()
    mounts.script.replies["find"] = envelope

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("find", {})

    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": envelope.status, "reason": envelope.reason}


CRASHES = [
    (Mount.VOICE, EntryPoint.ACT, RuntimeError(SECRET)),
    (Mount.VOICE, EntryPoint.ACT, KeyError(SECRET)),
    (Mount.VOICE, EntryPoint.ACT, TimeoutError(SECRET)),
    (Mount.OPERATOR, EntryPoint.SYSTEM_LOG, RuntimeError(SECRET)),
    (Mount.HOUSEHOLD, EntryPoint.NOTES_READ, OSError(SECRET)),
]
"""A use case of every mount, raising what a bug, a slow disk or a broken note would raise."""


@pytest.mark.parametrize(
    ("mount", "tool", "error"), CRASHES, ids=lambda v: getattr(v, "value", type(v).__name__)
)
async def test_an_exception_escaping_a_use_case_is_an_error_that_says_nothing(
    mount: Mount, tool: EntryPoint, error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mounts = Mounts()
    mounts.script.replies[tool.value] = error

    async with mounts.connect(mount, KEY_OF[mount]) as client:
        result = await client.call_tool(tool.value, VALID[tool])

    assert result.is_error is True
    assert result.structured_content is None
    assert [block.model_dump()["text"] for block in result.content] == [CRASH_TEXT]
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert (event.level, event.fields["error_type"]) == (LogLevel.ERROR, type(error).__name__)
    assert re.fullmatch(r"[\w.]+:\w+:\d+", str(event.fields["where"])), "a code location"
    assert event.context["tool"] == tool.value
    assert event.context["client_id"] == ("laptop" if mount is Mount.OPERATOR else "kitchen-node")
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.error_type == type(error).__name__
    assert mounts.guard.admitted == [], "this module admits only what reaches no use case"
    assert "zz4711zz" not in result.model_dump_json()
    assert "zz4711zz" not in repr(mounts.telemetry)
    assert "zz4711zz" not in caplog.text, "the SDK never saw the exception either"


async def test_a_detail_that_json_cannot_carry_is_reported_as_the_bug_it_is() -> None:
    mounts = Mounts()
    mounts.script.replies["find"] = ToolEnvelope.ok(detail={"mean": float("nan")})

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool("find", {})

    assert result.is_error is True
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert event.fields["error_type"] == "ValueError"


async def test_cancellation_is_not_a_crash_and_is_never_swallowed() -> None:
    mounts = Mounts()
    mounts.script.replies["act"] = asyncio.CancelledError()
    call = types.CallToolRequestParams(name="act", arguments=LIGHT_ON)

    with as_client("kitchen-node"), pytest.raises(asyncio.CancelledError):
        await handle(mounts.voice, "tools/call", call)

    assert mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED) == []
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.finished


def test_the_envelopes_above_cover_every_status_a_tool_result_can_have() -> None:
    # `needs_confirmation` is never a tool RESULT: it travels in the `_meta` of a round.
    assert {envelope.status for envelope in ENVELOPES} == set(EnvelopeStatus) - {
        EnvelopeStatus.NEEDS_CONFIRMATION
    }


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
    assert [c.started for c in mounts.guard.concluded] == [90.0], (
        "timed from the moment the call came in"
    )
    assert admitted.tool is EntryPoint.ACT
    assert concluded.ctx is admitted
    assert concluded.envelope == INVALID
    assert concluded.text is None, "what a person said is not handed on for a broken call"
    # In the trace it is a refused tool call, not a crash.
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": INVALID.status, "reason": INVALID.reason}
    assert span.error_type is None
    assert mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED) == []


async def test_when_admission_refuses_a_broken_call_that_refusal_is_the_answer() -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})
    mounts = Mounts()
    mounts.guard.refusal = limited

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool("act", {**LIGHT_ON, "action": MARKER})

    assert result.structured_content == limited.to_wire()
    assert [done.envelope for done in mounts.guard.concluded] == [limited]
    assert mounts.script.asked == []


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
    assert event.fields["error_type"] == "InvalidValueError"

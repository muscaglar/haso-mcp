"""Every status is a normal result; only an exception escaping a use case is an error.

And that error says nothing: the exception's message may quote what a client or a third party
wrote, so it reaches neither the client, nor a log event, nor the SDK's own logger.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from mcp import types

from haso_house.domain.entry_points import Mount
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY
from haso_mcp.voice_server import CRASH_TEXT
from tests.mcp_servers.harness import LIGHT_ON, Mounts, as_client, handle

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


@pytest.mark.parametrize("error", [RuntimeError(SECRET), KeyError(SECRET), TimeoutError(SECRET)])
async def test_an_exception_escaping_a_use_case_is_an_error_that_says_nothing(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mounts = Mounts()
    mounts.script.replies["act"] = error

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool("act", LIGHT_ON)

    assert result.is_error is True
    assert result.structured_content is None
    assert [block.model_dump()["text"] for block in result.content] == [CRASH_TEXT]
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert (event.level, event.fields) == (LogLevel.ERROR, {"error_type": type(error).__name__})
    assert event.context["tool"] == "act" and event.context["client_id"] == "kitchen-node"
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.error_type == type(error).__name__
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
    assert event.fields == {"error_type": "ValueError"}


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

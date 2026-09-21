"""What the hook tells telemetry: who called, how it ended, and never the key or the words."""

from __future__ import annotations

from starlette.types import Receive, Scope, Send

from haso_house.domain.entry_points import Mount
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.testing.elm_cottage import AUTOMATIONS_KEY, KITCHEN_NODE_KEY
from tests.routes_config.hook_harness import HookHarness

CALLER = {
    "request_id": "request-1",
    "client_id": "house-automations",
    "client_kind": "automation",
    "tool": "hook_announce",
}
SECRET_WORDS = "zx-marker-the-side-gate-code-is-4417"


async def test_a_queued_announcement_is_one_span_and_one_line_under_the_callers_context(
    harness: HookHarness,
) -> None:
    await harness.post()

    (span,) = harness.telemetry.spans_named(SpanName.HOOK_ANNOUNCE)
    (line,) = harness.telemetry.events_named(LogEvent.HOOK_ANNOUNCE)
    assert span.attributes == {"status": EnvelopeStatus.OK, "reason": None}
    assert span.finished
    assert span.error_type is None
    assert dict(span.context) == CALLER
    assert line.fields == {"status": EnvelopeStatus.OK, "reason": None}
    assert line.level is LogLevel.INFO
    assert dict(line.context) == CALLER
    assert harness.telemetry.metrics == []


async def test_the_use_case_runs_inside_the_bound_context(harness: HookHarness) -> None:
    harness.announce.answer = ToolEnvelope.because(ReasonCode.UNKNOWN_CLIENT)

    await harness.post()

    (line,) = harness.telemetry.events_named(LogEvent.HOOK_ANNOUNCE)
    assert line.fields == {
        "status": EnvelopeStatus.REFUSED,
        "reason": ReasonCode.UNKNOWN_CLIENT,
    }
    assert line.context["request_id"] == harness.announce.calls[0][0].request_id


async def test_a_403_names_the_key_owner_and_the_reason(harness: HookHarness) -> None:
    await harness.post(key=KITCHEN_NODE_KEY)

    (span,) = harness.telemetry.spans_named(SpanName.HOOK_ANNOUNCE)
    (line,) = harness.telemetry.events_named(LogEvent.HOOK_ANNOUNCE)
    assert span.attributes == {
        "status": EnvelopeStatus.REFUSED,
        "reason": ReasonCode.SCOPE_MISSING,
    }
    assert line.context["client_id"] == "kitchen-node"
    assert line.context["client_kind"] == "voice"


async def test_every_call_gets_its_own_request_id(harness: HookHarness) -> None:
    await harness.post()
    await harness.post(raw=b"not json")

    lines = harness.telemetry.events_named(LogEvent.HOOK_ANNOUNCE)
    assert [line.context["request_id"] for line in lines] == ["request-1", "request-2"]
    assert lines[1].fields["reason"] is ReasonCode.INVALID_ARGUMENTS


async def test_the_hook_span_nests_under_the_span_of_the_http_request(
    harness: HookHarness,
) -> None:
    routes = harness.app

    async def gate(scope: Scope, receive: Receive, send: Send) -> None:
        # Stands in for the pre-authentication gate, which opens `http.request` around every route.
        with harness.telemetry.span(SpanName.HTTP_REQUEST, mount=Mount.HOOKS):
            await routes(scope, receive, send)

    harness.app = gate

    await harness.post()

    (span,) = harness.telemetry.spans_named(SpanName.HOOK_ANNOUNCE)
    assert span.parent is not None
    assert span.parent.name is SpanName.HTTP_REQUEST


async def test_neither_the_key_nor_the_words_reach_telemetry(harness: HookHarness) -> None:
    await harness.post({"target": "kitchen-node", "text": SECRET_WORDS})
    await harness.post({"target": "kitchen-node", "text": SECRET_WORDS, "ttl_s": -1})
    await harness.post({"target": "kitchen-node", "text": SECRET_WORDS}, key=KITCHEN_NODE_KEY)
    await harness.post({"target": "kitchen-node", "text": SECRET_WORDS}, key="elm-no-such-key")

    recorded = repr((harness.telemetry.events, harness.telemetry.spans, harness.telemetry.metrics))
    assert len(harness.telemetry.events) == 3
    for secret in (SECRET_WORDS, AUTOMATIONS_KEY, KITCHEN_NODE_KEY, "elm-no-such-key", "Bearer"):
        assert secret not in recorded

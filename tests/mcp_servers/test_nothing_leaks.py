"""No credential, key or hash is reachable from a result, an error or a log.

The adapter is the part of this server that talks to strangers. Whatever it can reach, a bug in it
could hand out, so it is given nothing worth handing out: driving ports, a call guard and a
directory whose interface never exposes key material. And whatever a stranger sends, none of it
is quoted in a span or a log: not by this project's telemetry and not by the SDK's own.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from haso_house.domain import EntryPoint, Mount, ReasonCode, ToolEnvelope, TurnClaims, key_hash
from haso_house.ports import ResourceRefusedError
from haso_house.testing import KITCHEN_NODE_KEY
from tests.mcp_servers.harness import (
    CLEAN_TURN,
    KEY_OF,
    LIGHT_ON,
    OUTBOX_URI,
    VALID,
    Mounts,
    post,
    turn_meta,
)

HEADER_MARKER = "zzHEADERzz"


def _call(tool: str, arguments: object, **more: Any) -> tuple[str, dict[str, Any]]:
    return "tools/call", {"name": tool, "arguments": arguments, **more}


EVERY_KIND_OF_ANSWER: dict[Mount, list[tuple[str, dict[str, Any]]]] = {
    Mount.VOICE: [
        ("tools/list", {}),
        _call("act", LIGHT_ON, _meta=turn_meta()),  # ok
        _call("run_routine", VALID[EntryPoint.RUN_ROUTINE], _meta=turn_meta()),  # a refusal
        _call("act", {"action": 7}),  # broken arguments
        _call("registry_list", {}),  # a denial
        _call("find", {}),  # a crash
        ("resources/list", {}),
        ("resources/read", {"uri": OUTBOX_URI}),  # served
        ("resources/read", {"uri": "house://persona"}),  # refused
    ],
    Mount.OPERATOR: [
        ("tools/list", {}),
        _call("audit_tail", {}),
        _call("registry_list", {"kind": "x"}),
        _call("system_log", {}),
        _call("act", LIGHT_ON),
    ],
    Mount.HOUSEHOLD: [
        ("tools/list", {}),
        _call("agenda", VALID[EntryPoint.AGENDA], _meta=turn_meta()),
        _call("notes_search", {"query": "boiler", "limit": 99}),
        _call("notes_read", VALID[EntryPoint.NOTES_READ]),
        _call("act", LIGHT_ON),
    ],
}
"""Per mount, one of each: a listing, ok, broken arguments, a crash, a denial; on the voice mount
a refusal and the reads, served and refused, as well."""


@pytest.mark.parametrize("mount", list(EVERY_KIND_OF_ANSWER))
async def test_no_key_hash_or_header_reaches_a_result_an_error_or_a_log(
    mount: Mount, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mounts = Mounts()
    mounts.script.replies |= {
        "run_routine": ToolEnvelope.because(ReasonCode.NEVER_TIER),
        "find": RuntimeError("find fell over"),
        "context_document": ResourceRefusedError(ReasonCode.RATE_LIMITED),
        "system_log": RuntimeError("system_log fell over"),
        "notes_read": OSError("the notes folder fell over"),
    }

    async with mounts.http(mount, KEY_OF[mount]) as http:
        http.headers["X-Elm-Marker"] = HEADER_MARKER
        answers = [await post(http, *request) for request in EVERY_KIND_OF_ANSWER[mount]]

    said = "".join(answer.text + str(answer.headers) for answer in answers)
    logged = repr(mounts.telemetry) + caplog.text
    assert {answer.status_code for answer in answers} == {200, 400}
    assert '"isError":true' in said and "invalid_arguments" in said, "the crash and the refusal"
    for secret in (KEY_OF[mount], key_hash(KEY_OF[mount]), HEADER_MARKER, "Bearer"):
        assert secret not in said
        assert secret not in logged


INVENTED = "zzOpenTheFrontDoorzz"
"""Text no catalogue and no protocol holds: if it shows up anywhere, a client was quoted."""

OUTBOX_TOKEN = OUTBOX_URI.rpartition("/")[2]

QUOTABLE: dict[str, tuple[str, dict[str, Any], int | str, str, str]] = {
    "a-tool-name": (
        "tools/call",
        {"name": INVENTED * 150, "arguments": {}},
        1,
        INVENTED,
        "tools/call unknown",
    ),
    "a-name-where-none-belongs": (
        "tools/list",
        {"name": INVENTED},
        1,
        INVENTED,
        "tools/list unknown",
    ),
    "a-prompt-name": ("prompts/get", {"name": INVENTED}, 1, INVENTED, "prompts/get unknown"),
    "a-method": (f"zz/{INVENTED}", {"name": "act"}, 1, INVENTED, "unknown act"),
    "a-request-id": ("tools/list", {}, INVENTED * 150, INVENTED, "tools/list"),
    "a-request-id-with-a-sentence": ("tools/list", {}, "call 07700 900123", "07700", "tools/list"),
    "an-outbox-uri": ("resources/read", {"uri": OUTBOX_URI}, 1, OUTBOX_TOKEN, "resources/read"),
}
"""Per case: method, params, request id, what must not be quoted, and the SDK span's name."""


def _watched_sdk_tracer(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TracerProvider, InMemorySpanExporter]:
    """A real provider behind the SDK's tracer, as in production, and what it exports."""
    exported = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exported))
    monkeypatch.setattr("mcp.shared._otel._tracer", provider.get_tracer("mcp-python-sdk"))
    return provider, exported


QUOTED_WHERE = [
    *((Mount.VOICE, case) for case in QUOTABLE),
    (Mount.OPERATOR, "a-tool-name"),
    (Mount.HOUSEHOLD, "a-tool-name"),
]
"""One middleware makes a message safe on every mount, so every case is tried on one mount, and
each other server is shown to have put that middleware ahead of the SDK's span."""


@pytest.mark.parametrize(("mount", "case"), QUOTED_WHERE)
async def test_nothing_a_client_sent_is_quoted_by_the_sdks_own_span_or_by_a_log(
    mount: Mount,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The SDK opens a span per message, named after the method and `params.name` and tagged
    # with the request id, before it validates anything. With a tracer provider installed (as
    # in production) that span is exported, so all three are made safe before it opens.
    method, params, request_id, marker, span_name = QUOTABLE[case]
    caplog.set_level(logging.DEBUG)
    _, exported = _watched_sdk_tracer(monkeypatch)
    mounts = Mounts()

    async with mounts.http(mount, KEY_OF[mount]) as http:
        answer = (await post(http, method, params, request_id)).json()

    spans = exported.get_finished_spans()
    assert [span.name for span in spans] == [span_name], "the SDK's span was watched"
    traced = "".join(span.name + str(dict(span.attributes or {})) for span in spans)
    assert marker not in traced + repr(mounts.telemetry) + caplog.text
    assert answer.pop("id") == request_id, "the answer is still the answer to THAT request"
    if marker is INVENTED:
        assert INVENTED not in json.dumps(answer)


@pytest.mark.parametrize("request_id", [7, "elm-7f3a:b2.c_d"])
async def test_a_number_or_a_short_token_is_an_id_like_any_other(
    request_id: int | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, exported = _watched_sdk_tracer(monkeypatch)
    mounts = Mounts()

    async with mounts.http(Mount.VOICE, KITCHEN_NODE_KEY) as http:
        await post(http, "tools/list", {}, request_id)

    (span,) = exported.get_finished_spans()
    assert dict(span.attributes or {})["jsonrpc.request.id"] == str(request_id)


CLIENT_TRACE_ID = "0af7651916cd43dd8448eb211c80319c"


async def test_a_clients_trace_context_neither_parents_nor_marks_the_sdks_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The SDK parents its span on `_meta.traceparent` and copies `tracestate`, client free text
    # that OTLP exports, onto every span below it. Names and attributes would not show either.
    provider, exported = _watched_sdk_tracer(monkeypatch)
    trace = {
        "traceparent": f"00-{CLIENT_TRACE_ID}-b7ad6b7169203331-01",
        "tracestate": "x=call 07700 900123",
    }
    act = {"name": "act", "arguments": LIGHT_ON, "_meta": {**turn_meta(), **trace}}
    mounts = Mounts()

    async with mounts.http(Mount.VOICE, KITCHEN_NODE_KEY) as http:
        with provider.get_tracer("elm").start_as_current_span("http.request") as ambient:
            await post(http, "tools/call", act)

    (span,) = [span for span in exported.get_finished_spans() if span.name == "tools/call act"]
    assert span.parent == ambient.get_span_context(), "the trace stays the server's own"
    assert span.context is not None
    assert format(span.context.trace_id, "032x") != CLIENT_TRACE_ID
    assert not span.context.trace_state
    assert mounts.script.only.ctx.claims == TurnClaims.from_meta(CLEAN_TURN), "the claim survives"

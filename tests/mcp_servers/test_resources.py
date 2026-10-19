"""The five resources of the voice mount, and the ONE answer to every read that is refused."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import timedelta

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from haso_house.domain import (
    ClientId,
    ContextDocument,
    EntryPoint,
    EnvelopeStatus,
    Mount,
    OutboxItem,
    OutboxItemId,
    OutboxPriority,
    ReasonCode,
    Scope,
    ToolEnvelope,
    TurnClaims,
)
from haso_house.ports import LogEvent, ResourceRefusedError, SpanName
from haso_house.testing import ELM_EPOCH, KITCHEN_NODE_KEY, kitchen_node
from tests.mcp_servers.harness import (
    NARROW_KEY,
    OUTBOX_URI,
    Mounts,
    as_client,
    handle,
    narrow_house,
    post,
)

WASHING = OutboxItem(
    item_id=OutboxItemId("ob-7f3a"),
    client_id=ClientId("kitchen-node"),
    text="The washing machine has finished.",
    priority=OutboxPriority.NORMAL,
    created_at=ELM_EPOCH,
    expires_at=ELM_EPOCH + timedelta(minutes=5),
    tainted=True,
)
VOCABULARY = "house://vocabulary"
REFUSALS = [
    ReasonCode.RATE_LIMITED,
    # A read that cannot be SERVED is refused with its `unavailable` reason (the house map or the
    # vocabulary before the mirror has synced, an outbox whose queue does not answer) and looks the
    # same.
    ReasonCode.HOUSE_NOT_SYNCED,
]
"""One reason of each status a use case refuses a read with: the adapter treats all alike."""


async def test_the_four_context_documents_are_listed_in_order_and_no_outbox_ever_is() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        listed = (await client.list_resources()).resources

    assert [resource.uri for resource in listed] == [document.value for document in ContextDocument]
    assert [resource.uri for resource in listed][-1] == VOCABULARY, "added after the other three"
    assert all(resource.description for resource in listed)
    assert not any("outbox" in resource.uri for resource in listed)
    (vocabulary,) = (resource for resource in listed if resource.uri == VOCABULARY)
    assert (vocabulary.name, vocabulary.description) == (
        "vocabulary",
        "Names the caller is likely to say, one per line, most likely first: a spelling aid for"
        " speech to text.",
    )


@pytest.mark.parametrize("document", list(ContextDocument))
async def test_a_context_document_is_served_as_plain_text_from_the_read_use_case(
    document: ContextDocument,
) -> None:
    mounts = Mounts()
    mounts.script.replies["context_document"] = "Speak plainly. Never guess."

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.read_resource(document.value)

    (content,) = result.contents
    assert isinstance(content, types.TextResourceContents)
    assert (content.uri, content.mime_type) == (document.value, "text/plain")
    assert content.text == "Speak plainly. Never guess."
    asked = mounts.script.only
    assert (asked.method, asked.request) == ("context_document", document)
    assert (asked.ctx.tool, asked.ctx.client) == (EntryPoint.RESOURCE_CONTEXT, kitchen_node())
    assert asked.ctx.claims == TurnClaims.untrusted(), "a read is made outside any turn"
    assert result.cache_scope == "private" and result.ttl_ms == 0
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": EnvelopeStatus.OK, "reason": None}


async def test_the_outbox_is_served_as_one_json_item_holding_the_documented_page() -> None:
    mounts = Mounts()
    mounts.script.replies["read_outbox"] = (WASHING,)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.read_resource(OUTBOX_URI)

    (content,) = result.contents
    assert isinstance(content, types.TextResourceContents)
    assert (content.uri, content.mime_type) == (OUTBOX_URI, "application/json")
    assert json.loads(content.text) == {"items": [WASHING.to_wire()]}
    asked = mounts.script.only
    assert (asked.method, asked.request) == ("read_outbox", OUTBOX_URI)
    assert (asked.ctx.tool, asked.ctx.client) == (EntryPoint.RESOURCE_OUTBOX, kitchen_node())


async def test_an_empty_outbox_is_an_empty_page_and_not_an_error() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.read_resource(OUTBOX_URI)

    (content,) = result.contents
    assert isinstance(content, types.TextResourceContents)
    assert json.loads(content.text) == {"items": []}


@pytest.mark.parametrize("reason", REFUSALS)
@pytest.mark.parametrize("uri", ["house://persona", VOCABULARY, OUTBOX_URI])
async def test_a_refused_read_is_answered_exactly_like_an_unknown_resource(
    uri: str, reason: ReasonCode
) -> None:
    mounts = Mounts()
    mounts.script.replies["context_document"] = ResourceRefusedError(reason)
    mounts.script.replies["read_outbox"] = ResourceRefusedError(reason)

    async with mounts.http(Mount.VOICE, KITCHEN_NODE_KEY) as http:
        refused = await post(http, "resources/read", {"uri": uri})
        unknown = await post(http, "resources/read", {"uri": "house://no-such-thing"})

    assert refused.status_code == unknown.status_code == 400
    assert refused.json() == unknown.json()
    assert refused.json()["error"] == {"code": -32602, "message": "Unknown resource"}
    refused_span, unknown_span = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    expected = ToolEnvelope.because(reason)
    assert refused_span.attributes == {"status": expected.status, "reason": reason}
    assert unknown_span.attributes["reason"] is ReasonCode.OUT_OF_SCOPE
    assert refused_span.error_type is None, "a refusal is an outcome, not a failure"


async def test_a_uri_no_resource_has_costs_a_token_and_is_audited_like_any_call() -> None:
    mounts = Mounts()
    await mounts.clock.advance(90)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        with pytest.raises(MCPError):
            await client.read_resource("house://zzMARKERzz")

    ((admitted, charged),) = mounts.guard.admitted
    (concluded,) = mounts.guard.concluded
    assert charged is True and admitted.tool is EntryPoint.RESOURCE_CONTEXT
    assert concluded.envelope == ToolEnvelope.because(ReasonCode.OUT_OF_SCOPE)
    assert [c.started for c in mounts.guard.concluded] == [90.0], (
        "timed from the moment the read came in"
    )
    assert mounts.script.asked == []
    assert "zzMARKERzz" not in repr(mounts.telemetry)


async def test_when_admission_refuses_a_probe_that_refusal_is_what_is_accounted() -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})
    mounts = Mounts()
    mounts.guard.refusal = limited

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        with pytest.raises(MCPError) as refusal:
            await client.read_resource("house://no-such-thing")

    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown resource")
    assert [done.envelope for done in mounts.guard.concluded] == [limited]
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes["reason"] is ReasonCode.RATE_LIMITED


@pytest.mark.parametrize("identity", ["kitchen-node", "laptop", "retired-node"])
async def test_whoever_may_not_read_the_documents_is_listed_none(identity: str) -> None:
    # A node whose key lacks `house:read`, a client of another kind, a suspended client.
    mounts = Mounts()
    if identity == "kitchen-node":
        mounts = Mounts(document=narrow_house(Scope.HOUSE_ACT, Scope.NODE_SELF))

    with as_client(identity):
        listing = await handle(mounts.voice, "resources/list", types.PaginatedRequestParams())

    assert listing.resources == []


async def test_a_key_whose_scopes_do_not_open_a_resource_never_reaches_its_use_case() -> None:
    # Default deny in the adapter too, as for tools: the stub use cases would serve anybody.
    mounts = Mounts(document=narrow_house(Scope.HOUSE_ACT))

    async with mounts.http(Mount.VOICE, NARROW_KEY) as http:
        document = await post(http, "resources/read", {"uri": "house://persona"})
        vocabulary = await post(http, "resources/read", {"uri": VOCABULARY})
        outbox = await post(http, "resources/read", {"uri": OUTBOX_URI})
        unknown = await post(http, "resources/read", {"uri": "house://no-such-thing"})

    assert document.json() == vocabulary.json() == outbox.json() == unknown.json()
    assert document.json()["error"] == {"code": -32602, "message": "Unknown resource"}
    assert mounts.script.asked == [], "no use case was asked"
    assert [charged for _, charged in mounts.guard.admitted] == [True, True, True, True]
    assert [done.envelope.reason for done in mounts.guard.concluded] == [
        ReasonCode.SCOPE_MISSING,
        ReasonCode.SCOPE_MISSING,
        ReasonCode.SCOPE_MISSING,
        ReasonCode.SCOPE_MISSING,
    ]


@pytest.mark.parametrize("uri", ["house://persona", OUTBOX_URI])
@pytest.mark.parametrize("identity", ["laptop", "retired-node"])
async def test_a_client_this_mount_does_not_serve_never_reaches_a_use_case(
    identity: str, uri: str
) -> None:
    # What the HTTP door already turned away (another kind, a suspended client) is checked
    # again. The read is still admitted and concluded, so the REAL guard's refusal is audited.
    mounts = Mounts()

    with as_client(identity), pytest.raises(MCPError) as refusal:
        await handle(mounts.voice, "resources/read", types.ReadResourceRequestParams(uri=uri))

    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown resource")
    assert mounts.script.asked == []
    assert [done.envelope.reason for done in mounts.guard.concluded] == [ReasonCode.SCOPE_MISSING]


@pytest.mark.parametrize("identity", [None, "nobody"])
async def test_a_caller_without_an_identity_is_told_the_resource_does_not_exist(
    identity: str | None,
) -> None:
    mounts = Mounts()
    read = types.ReadResourceRequestParams(uri="house://persona")

    caller = as_client(identity) if identity else contextlib.nullcontext()
    with caller, pytest.raises(MCPError) as refusal:
        await handle(mounts.voice, "resources/read", read)

    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown resource")
    assert mounts.script.asked == [] and mounts.guard.admitted == []
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    assert event.context == {"request_id": "request-1", "tool": "resource_context"}


async def test_a_use_case_that_raises_on_a_read_is_an_internal_error_that_says_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    mounts = Mounts()
    mounts.script.replies["read_outbox"] = RuntimeError("the garage code is zz4711zz")

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        with pytest.raises(MCPError) as crash:
            await client.read_resource(OUTBOX_URI)

    assert (crash.value.code, crash.value.message) == (-32603, "Internal error")
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert event.fields["error_type"] == "RuntimeError"
    assert event.context["tool"] == "resource_outbox"
    assert "zz4711zz" not in caplog.text + repr(mounts.telemetry)

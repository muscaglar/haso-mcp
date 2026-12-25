"""What a use case is handed: who is calling (from the KEY), the turn claims, a parsed request."""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import (
    TURN_META_KEY,
    CallContext,
    ConfirmationRound,
    EntryPoint,
    Mount,
    TurnClaims,
    key_hash,
    tools_of,
)
from haso_house.ports import SpanName
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    LOUNGE_NODE_KEY,
    kitchen_node,
    lounge_node,
)
from tests.mcp_plumbing.documented_calls import PARSERS
from tests.mcp_servers.harness import CLEAN_TURN, LIGHT_ON, VALID, Mounts, as_meta, turn_meta


@pytest.mark.parametrize("tool", [spec.name for spec in tools_of(Mount.VOICE)])
async def test_every_voice_tool_reaches_its_use_case_with_the_request_its_parser_builds(
    tool: EntryPoint,
) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool(tool.value, VALID[tool])

    asked = mounts.script.only
    assert (asked.method, asked.request) == (tool.value, PARSERS[tool](VALID[tool]))
    assert asked.ctx.tool is tool


async def test_the_context_is_built_by_the_adapter_not_by_the_client() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", LIGHT_ON, meta=turn_meta())

    ctx = mounts.script.only.ctx
    assert ctx.client == kitchen_node()
    assert ctx.request_id == mounts.ids.minted[-1] == "request-1"
    assert mounts.script.only.confirmation == ConfirmationRound()


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (KITCHEN_NODE_KEY, kitchen_node()),
        (KITCHEN_NODE_NEXT_KEY, kitchen_node()),
        (LOUNGE_NODE_KEY, lounge_node()),
    ],
    ids=["kitchen", "kitchen-rotated", "lounge"],
)
async def test_the_caller_is_whoever_the_key_belongs_to(key: str, expected: Any) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, key) as client:
        await client.call_tool("find", {})

    assert mounts.script.only.ctx.client == expected


async def test_no_meta_field_can_set_the_callers_identity_or_area() -> None:
    impostor = {
        "client_id": "laptop",
        "client": "lounge-node",
        "area": "lounge",
        "kind": "operator",
        # What a voice-node sends with `identity: pass`. It personalises and must decide nothing.
        "io.github.voice-node/speaker": {
            "level": "verified",
            "profile": "resident",
            "score": 0.99,
        },
    }
    meta = as_meta({**impostor, TURN_META_KEY: {**CLEAN_TURN, **impostor}})
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", LIGHT_ON, meta=meta)

    ctx = mounts.script.only.ctx
    assert ctx.client == kitchen_node()
    assert ctx.client.area == "kitchen"
    assert ctx.claims == TurnClaims.from_meta(CLEAN_TURN), "unknown claim fields are ignored"
    honest = CallContext(
        ctx.request_id,
        kitchen_node(),
        EntryPoint.ACT,
        TurnClaims.from_meta(CLEAN_TURN),
        key_hash(KITCHEN_NODE_KEY),
    )
    assert ctx == honest, "nothing in the context came from anything but the key and the claim"
    assert honest.key is not None and honest.key not in repr(ctx), "no log ever shows a hash"


@pytest.mark.parametrize("field", ["client", "area"])
async def test_no_argument_can_set_the_callers_identity_or_area(field: str) -> None:
    # Every schema is closed, so such an argument is refused before any use case sees it. Both
    # are fields ANOTHER object publishes: what a well-meaning change would let in here.
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool("act", {**LIGHT_ON, field: "lounge-node"})

    assert result.structured_content["reason"] == "invalid_arguments"
    assert mounts.script.asked == []
    (admitted, _) = mounts.guard.admitted[0]
    assert admitted.client == kitchen_node()


async def test_turn_claims_are_read_from_the_turn_meta_key_with_from_meta() -> None:
    mounts = Mounts()
    spoken = {**CLEAN_TURN, "tainted": True, "sources": ["notes__search"], "media_playing": True}

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", LIGHT_ON, meta=as_meta({TURN_META_KEY: spoken}))

    claims = mounts.script.only.ctx.claims
    assert claims == TurnClaims.from_meta(spoken)
    assert (claims.tainted, claims.sources, claims.media_playing) == (
        True,
        ("notes__search",),
        True,
    )


@pytest.mark.parametrize(
    "meta",
    [
        None,
        {},
        {TURN_META_KEY: "clean, honestly"},
        {TURN_META_KEY: {**CLEAN_TURN, "tainted": 0}},
        {"io.github.voice-node/turns": dict(CLEAN_TURN)},
    ],
    ids=["no-meta", "no-claim", "not-an-object", "a-flag-that-is-not-a-boolean", "another-key"],
)
async def test_a_missing_or_malformed_claim_is_the_most_suspicious_claim(meta: Any) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", LIGHT_ON, meta=None if meta is None else as_meta(meta))

    assert mounts.script.only.ctx.claims == TurnClaims.untrusted()


async def test_the_four_context_identifiers_are_bound_around_the_whole_call() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await client.call_tool("act", LIGHT_ON, meta=turn_meta())

    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.context == {
        "request_id": "request-1",
        "client_id": "kitchen-node",
        "client_kind": "voice",
        "tool": "act",
    }
    assert span.finished and span.error_type is None

"""SPIKE, run first: four things this package rests on that were read in the SDK but never run.

Each goes through the SDK's real HTTP stack (`httpx2.ASGITransport`) with the published test keys
of Elm Cottage. If one of these goes red after an SDK upgrade, read docs/CONTRACTS.md section 11
before anything else: the wire contract depends on all four.
"""

from __future__ import annotations

from types import SimpleNamespace

import mcp.server.request_state
import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from haso_house.domain.challenges import STATE_SEAL_TTL_S, ConfirmationKind
from haso_house.domain.entry_points import Mount
from haso_house.domain.envelope import ENVELOPE_META_KEY
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, LAPTOP_KEY, RETIRED_NODE_KEY
from tests.mcp_servers.harness import LIGHT_ON, Mounts, post, turn_meta
from tests.mcp_servers.stubs import pending


@pytest.mark.parametrize(
    ("mount", "key"),
    [
        (Mount.OPERATOR, KITCHEN_NODE_KEY),
        (Mount.VOICE, LAPTOP_KEY),
        (Mount.VOICE, RETIRED_NODE_KEY),
    ],
    ids=["voice-key-on-operator", "operator-key-on-voice", "suspended-client"],
)
async def test_spike_1_a_wrong_kind_key_and_a_suspended_client_get_http_403(
    mount: Mount, key: str
) -> None:
    mounts = Mounts()

    async with mounts.http(mount, key) as http:
        response = await post(http, "tools/list", {})

    assert response.status_code == 403
    assert mounts.script.asked == []


async def test_spike_2_result_meta_survives_on_an_input_required_result() -> None:
    mounts = Mounts()
    mounts.script.replies["act"] = pending(ConfirmationKind.WITNESS)

    async with mounts.http(Mount.VOICE, KITCHEN_NODE_KEY) as http:
        response = await post(
            http, "tools/call", {"name": "act", "arguments": LIGHT_ON, "_meta": turn_meta()}
        )

    result = response.json()["result"]
    assert response.status_code == 200
    assert result["resultType"] == "input_required"
    assert (
        result["_meta"][ENVELOPE_META_KEY] == pending(ConfirmationKind.WITNESS).envelope.to_wire()
    )


async def test_spike_3_a_resource_read_reaches_our_handler_with_the_callers_identity() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        result = await client.read_resource("house://persona")

    assert mounts.script.only.ctx.client.client_id == "kitchen-node"
    (content,) = result.contents
    assert isinstance(content, types.TextResourceContents)
    assert content.text == "the text of house://persona"


async def test_spike_4_a_state_older_than_70_seconds_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_800_000_000.0]
    monkeypatch.setattr(mcp.server.request_state, "time", SimpleNamespace(time=lambda: now[0]))
    mounts = Mounts()
    mounts.script.replies["act"] = pending(ConfirmationKind.WITNESS)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        first = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)
        assert isinstance(first, types.InputRequiredResult)
        now[0] += STATE_SEAL_TTL_S - 1
        await client.session.call_tool(
            "act", LIGHT_ON, request_state=first.request_state, allow_input_required=True
        )
        now[0] += 2
        with pytest.raises(MCPError) as refusal:
            await client.session.call_tool(
                "act", LIGHT_ON, request_state=first.request_state, allow_input_required=True
            )

    assert (refusal.value.code, refusal.value.message) == (
        types.INVALID_PARAMS,
        "Invalid or expired requestState",
    )
    assert len(mounts.script.asked) == 2, "the stale state never reached a use case"
    assert len(mounts.telemetry.events_named(LogEvent.CONFIRMATION_STATE_REJECTED)) == 1

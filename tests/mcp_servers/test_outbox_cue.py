"""`BusOutboxCue` and the listen stream: a payload-free "read your outbox again" for one node.

`httpx2.ASGITransport` buffers a whole response, so a stream is either driven frame by frame
through the real HTTP stack (`Mounts.stream`, with a real key) or through the SDK's in-process
client, which skips authentication: `as_client` then gives the call its identity.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from mcp import Client
from mcp.client.subscriptions import ResourceUpdated, Subscription, ToolsListChanged
from mcp.shared.exceptions import MCPError

from haso_house.domain import ClientId, Mount, Scope
from haso_house.ports import LogEvent, MetricName
from haso_house.testing import KITCHEN_NODE_KEY
from haso_mcp.voice_server import MAX_STREAMS_PER_NODE
from tests.mcp_servers.harness import (
    NARROW_KEY,
    OUTBOX_URI,
    WAIT_S,
    Mounts,
    as_client,
    narrow_house,
)

OTHER_URI = "house://outbox/elm-lounge-outbox-token"
LISTEN = {"notifications": {"resourceSubscriptions": [OUTBOX_URI]}}


async def test_over_http_a_node_is_acknowledged_cued_and_let_go_and_its_slot_is_freed() -> None:
    mounts = Mounts()

    for _ in range(MAX_STREAMS_PER_NODE + 1):  # a slot that was not freed would run out
        async with mounts.stream(
            Mount.VOICE, KITCHEN_NODE_KEY, "subscriptions/listen", LISTEN
        ) as stream:
            assert await stream.status() == 200
            acknowledged = await stream.message()
            await mounts.cue.cue(OTHER_URI)
            await mounts.cue.cue(OUTBOX_URI)
            cued = await stream.message()

        assert acknowledged["method"] == "notifications/subscriptions/acknowledged"
        assert acknowledged["params"]["notifications"] == LISTEN["notifications"]
        assert cued["method"] == "notifications/resources/updated"
        assert cued["params"]["uri"] == OUTBOX_URI, "and the other node's cue never arrived"


async def test_a_key_without_node_self_is_told_there_is_nothing_to_listen_to() -> None:
    mounts = Mounts(document=narrow_house(Scope.HOUSE_ACT, Scope.HOUSE_READ))

    # Read frame by frame: were the stream served after all, a buffering client would wait
    # for its end for ever instead of failing here.
    async with mounts.stream(Mount.VOICE, NARROW_KEY, "subscriptions/listen", LISTEN) as stream:
        status, refused = await stream.status(), await stream.body()

    assert status == 404
    assert refused["error"] == {"code": -32601, "message": "Method not found"}
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    assert event.fields == {"mount": Mount.VOICE}
    assert event.context == {
        "request_id": "request-1",
        "client_id": "kitchen-node",
        "client_kind": "voice",
        "tool": "resource_outbox",
    }
    assert mounts.telemetry.total(MetricName.TOOL_DENIALS, mount=Mount.VOICE) == 1


@pytest.mark.parametrize("identity", [None, "laptop", "retired-node", "nobody"])
async def test_only_a_node_with_an_outbox_may_open_a_listen_stream(identity: str | None) -> None:
    mounts = Mounts()

    caller = as_client(identity) if identity else contextlib.nullcontext()

    async with Client(mounts.voice) as client:
        with caller, pytest.raises(MCPError) as refusal:
            await _listen(client)

    assert (refusal.value.code, refusal.value.message) == (-32601, "Method not found")
    assert mounts.telemetry.total(MetricName.TOOL_DENIALS, mount=Mount.VOICE) == 1


async def test_one_node_cannot_take_the_streams_of_the_others() -> None:
    mounts = Mounts()

    async with Client(mounts.voice) as client, contextlib.AsyncExitStack() as streams:
        with as_client("kitchen-node"):
            for _ in range(MAX_STREAMS_PER_NODE):
                await streams.enter_async_context(
                    client.listen(resource_subscriptions=[OUTBOX_URI])
                )
            with pytest.raises(MCPError) as refusal:
                await _listen(client)
        with as_client("lounge-node"):
            await _listen(client)

    assert (refusal.value.code, refusal.value.message) == (-32603, "Subscription limit reached")
    assert MAX_STREAMS_PER_NODE < 5


async def test_ending_the_streams_lets_a_node_go_gracefully_and_listen_again() -> None:
    mounts = Mounts()

    async with Client(mounts.voice) as client:
        with as_client("kitchen-node"):
            async with client.listen(resource_subscriptions=[OUTBOX_URI]) as stream:
                mounts.cue.end_streams([ClientId("kitchen-node")])
                events = await asyncio.wait_for(_drain(stream), WAIT_S)
            async with client.listen(resource_subscriptions=[OUTBOX_URI]) as again:
                await mounts.cue.cue(OUTBOX_URI)
                event = await asyncio.wait_for(anext(again), WAIT_S)

    assert events == []
    assert event == ResourceUpdated(uri=OUTBOX_URI)


async def test_ending_one_nodes_streams_leaves_the_others_listening() -> None:
    # A node takes the end of its stream for the end of its connection: it drops the call it has
    # in flight, and is away for a second. Another client's edit is no reason for that.
    mounts = Mounts()

    async with Client(mounts.voice) as client, contextlib.AsyncExitStack() as streams:
        with as_client("lounge-node"):
            lounge = await streams.enter_async_context(client.listen(tools_list_changed=True))
        with as_client("kitchen-node"):
            kitchen = await streams.enter_async_context(client.listen(tools_list_changed=True))
        mounts.cue.end_streams([ClientId("kitchen-node"), ClientId("nobody")])
        ended = await asyncio.wait_for(_drain(kitchen), WAIT_S)
        await mounts.cue.tools_changed()
        event = await asyncio.wait_for(anext(lounge), WAIT_S)

    assert ended == []
    assert event == ToolsListChanged()


async def test_a_closed_cue_lets_every_node_go_and_serves_nobody_again() -> None:
    # Shutdown: a node that listened again at once would hold the HTTP server open.
    mounts = Mounts()

    async with Client(mounts.voice) as client:
        with as_client("kitchen-node"):
            async with client.listen(resource_subscriptions=[OUTBOX_URI]) as stream:
                mounts.cue.close()
                events = await asyncio.wait_for(_drain(stream), WAIT_S)
            with pytest.raises(MCPError) as refusal:
                await _listen(client)

    assert events == []
    assert (refusal.value.code, refusal.value.message) == (-32601, "Method not found")


async def _listen(client: Client) -> None:
    async with asyncio.timeout(WAIT_S), client.listen(resource_subscriptions=[OUTBOX_URI]):
        pass


async def _drain(stream: Subscription) -> list[object]:
    return [event async for event in stream]

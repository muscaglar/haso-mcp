"""What `tools/list` publishes: the catalogue's tools, their documented schemas, nothing else."""

from __future__ import annotations

import json

import pytest
from mcp import types

from haso_house.domain.entry_points import ENTRY_POINTS, EntryKind, EntryPoint, Mount, tools_of
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, LAPTOP_KEY
from haso_mcp.schemas import TOOL_DESCRIPTIONS, TOOL_SCHEMAS
from tests.mcp_servers.harness import Mounts, as_client, handle, post

KEY_OF = {Mount.VOICE: KITCHEN_NODE_KEY, Mount.OPERATOR: LAPTOP_KEY}


@pytest.mark.parametrize("mount", list(KEY_OF))
async def test_every_tool_is_listed_in_catalogue_order_with_exactly_its_published_schema(
    mount: Mount,
) -> None:
    mounts = Mounts()

    async with mounts.connect(mount, KEY_OF[mount]) as client:
        tools = (await client.list_tools()).tools

    assert [tool.name for tool in tools] == [spec.name.value for spec in tools_of(mount)]
    for tool in tools:
        entry = EntryPoint(tool.name)
        assert tool.input_schema == dict(TOOL_SCHEMAS[entry])
        assert tool.description == TOOL_DESCRIPTIONS[entry]


@pytest.mark.parametrize("mount", list(KEY_OF))
async def test_no_tool_publishes_an_output_schema_or_a_header_annotation(mount: Mount) -> None:
    # An SDK client re-validates structured content against an output schema and would raise on
    # the first additive field; `x-mcp-header` would mirror an argument into a request header.
    mounts = Mounts()

    async with mounts.http(mount, KEY_OF[mount]) as http:
        listing = (await post(http, "tools/list", {})).json()["result"]

    assert all("outputSchema" not in tool for tool in listing["tools"])
    assert "x-mcp-header" not in json.dumps(listing)
    assert listing["cacheScope"] == "private", "a listing differs per key: never share it"


async def test_the_two_servers_are_separate_objects_with_disjoint_tool_sets() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as voice:
        voice_tools = {tool.name for tool in (await voice.list_tools()).tools}
    async with mounts.connect(Mount.OPERATOR, LAPTOP_KEY) as operator:
        operator_tools = {tool.name for tool in (await operator.list_tools()).tools}

    assert mounts.voice is not mounts.operator
    assert voice_tools and operator_tools
    assert not voice_tools & operator_tools


async def test_no_resource_and_no_hook_entry_point_is_a_tool() -> None:
    not_tools = {
        spec.name.value for spec in ENTRY_POINTS.values() if spec.kind is not EntryKind.TOOL
    }
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        listed = {tool.name for tool in (await client.list_tools()).tools}

    assert not_tools == {"hook_announce", "resource_context", "resource_outbox"}
    assert not listed & not_tools


async def test_a_listing_is_a_copy_that_nobody_can_use_to_edit_the_catalogue() -> None:
    mounts = Mounts()

    with as_client("kitchen-node"):
        first = await handle(mounts.voice, "tools/list", types.PaginatedRequestParams())
        first.tools[1].input_schema["properties"].clear()
        second = await handle(mounts.voice, "tools/list", types.PaginatedRequestParams())

    assert second.tools[1].input_schema == dict(TOOL_SCHEMAS[EntryPoint.ACT])

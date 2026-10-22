"""The two scene tools on the voice mount: listed with the policy's opt-in, described per caller.

The description of `run_scene` is built at every `tools/list` from the scenes THAT caller may see,
and a node that keeps its tool list is told, on its listen stream, when the scenes changed.
"""

from __future__ import annotations

import pytest
from mcp.shared.exceptions import MCPError

from haso_house.domain import ClientId, EntryPoint, Mount
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY
from haso_mcp.descriptions import TOOL_DESCRIPTIONS
from tests.mcp_servers.harness import VALID, Mounts

TOOLS_CHANGED = {"notifications": {"toolsListChanged": True}}


async def _listed(mounts: Mounts, key: str) -> dict[str, str]:
    async with mounts.connect(Mount.VOICE, key) as client:
        tools = await client.list_tools()
    return {tool.name: tool.description or "" for tool in tools.tools}


async def test_run_scene_names_the_scenes_each_caller_may_see_and_no_other() -> None:
    mounts = Mounts()
    mounts.script.scene_names[ClientId("kitchen-node")] = ("date night", "cooking time")

    kitchen = await _listed(mounts, KITCHEN_NODE_KEY)
    lounge = await _listed(mounts, LOUNGE_NODE_KEY)

    plain = TOOL_DESCRIPTIONS[EntryPoint.RUN_SCENE]
    assert kitchen["run_scene"] == f'{plain} Scenes: "date night"; "cooking time".'
    assert lounge["run_scene"] == plain
    assert kitchen["save_scene"] == lounge["save_scene"] == TOOL_DESCRIPTIONS[EntryPoint.SAVE_SCENE]


async def test_with_no_agent_scenes_neither_tool_is_listed_or_answered() -> None:
    mounts = Mounts(scenes=False)

    listed = await _listed(mounts, KITCHEN_NODE_KEY)
    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        with pytest.raises(MCPError):
            await client.call_tool("save_scene", VALID[EntryPoint.SAVE_SCENE])

    assert not {"run_scene", "save_scene"} & set(listed)
    assert mounts.script.asked == []


async def test_a_listening_node_is_told_to_list_its_tools_again() -> None:
    mounts = Mounts()

    async with mounts.stream(
        Mount.VOICE, KITCHEN_NODE_KEY, "subscriptions/listen", TOOLS_CHANGED
    ) as stream:
        assert await stream.status() == 200
        await stream.message()  # the acknowledgement
        await mounts.cue.tools_changed()
        cued = await stream.message()

    assert cued["method"] == "notifications/tools/list_changed"

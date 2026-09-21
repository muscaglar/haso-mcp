"""Default deny, on BOTH paths: what a key's scopes do not open is not listed and does not exist.

Every test here goes red if the visibility check is taken out of `tools/list` or out of
`tools/call`: the stub use cases answer `ok` to anything that reaches them.
"""

from __future__ import annotations

import contextlib

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from haso_house.domain.clients import Client
from haso_house.domain.entry_points import ENTRY_POINTS, EntryPoint, Mount
from haso_house.domain.ids import ClientId
from haso_house.domain.scopes import Scope
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, LAPTOP_KEY, elm_clients
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.static_clients import StaticClientDirectory
from tests.mcp_servers.harness import (
    LIGHT_ON,
    NARROW_KEY,
    VALID,
    Mounts,
    as_client,
    handle,
    narrow_house,
    post,
)

INVENTED = "zzOpenTheFrontDoorzz"
"""A tool name no catalogue holds: if it shows up anywhere, client text was repeated."""

KITCHEN = (Mount.VOICE, KITCHEN_NODE_KEY, "kitchen-node")
LAPTOP = (Mount.OPERATOR, LAPTOP_KEY, "laptop")
"""Each mount with a key it serves. The rules exist once per mount, so they are tested twice."""

READ_ONLY = (Scope.HOUSE_READ, Scope.NODE_SELF)
"""The scopes of a key that lacks `house:act`."""


def _assert_denied_once(mounts: Mounts, mount: Mount) -> None:
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    assert (event.level, event.fields) == (LogLevel.WARNING, {"mount": mount})
    assert mounts.telemetry.total(MetricName.TOOL_DENIALS, mount=mount) == 1
    assert mounts.script.asked == [], "no use case ran"
    assert mounts.guard.admitted == [] and mounts.guard.concluded == []


async def test_a_key_without_house_act_is_not_shown_any_actuating_tool() -> None:
    mounts = Mounts(document=narrow_house(*READ_ONLY))

    async with mounts.connect(Mount.VOICE, NARROW_KEY) as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]

    assert listed == ["find", "query", "node_hello", "outbox_ack"]
    assert not any(ENTRY_POINTS[EntryPoint(name)].actuates for name in listed)


@pytest.mark.parametrize(
    "tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE, EntryPoint.HANDLE_UTTERANCE]
)
async def test_a_key_without_house_act_calling_an_actuating_tool_is_told_it_does_not_exist(
    tool: EntryPoint,
) -> None:
    mounts = Mounts(document=narrow_house(*READ_ONLY))

    async with mounts.connect(Mount.VOICE, NARROW_KEY) as client:
        with pytest.raises(MCPError) as refusal:
            await client.call_tool(tool.value, VALID[tool])

    assert (refusal.value.code, refusal.value.message, refusal.value.data) == (
        -32602,
        "Unknown tool",
        None,
    )
    _assert_denied_once(mounts, Mount.VOICE)
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    assert event.context == {
        "request_id": "request-1",
        "client_id": "kitchen-node",
        "client_kind": "voice",
        "tool": tool.value,
    }


@pytest.mark.parametrize(
    ("mount", "key", "client_id", "name", "logged_as"),
    [
        (*KITCHEN, INVENTED, None),
        (*KITCHEN, "ACT", None),
        (*KITCHEN, "registry_list", "registry_list"),
        (*KITCHEN, "resource_context", "resource_context"),
        (*LAPTOP, INVENTED, None),
        (*LAPTOP, "act", "act"),
    ],
)
async def test_a_tool_the_mounts_catalogue_does_not_hold_is_denied_the_same_way(
    mount: Mount, key: str, client_id: str, name: str, logged_as: str | None
) -> None:
    mounts = Mounts()

    async with mounts.http(mount, key) as http:
        missing = await post(http, "tools/call", {"name": name, "arguments": LIGHT_ON})

    assert missing.status_code == 400
    assert missing.json()["error"] == {"code": -32602, "message": "Unknown tool"}
    _assert_denied_once(mounts, mount)
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    who = {"request_id": "request-1", "client_id": client_id, "client_kind": mount.value}
    assert event.context == (who if logged_as is None else {**who, "tool": logged_as})


async def test_a_denial_is_the_same_answer_whether_the_tool_exists_or_not() -> None:
    mounts = Mounts(document=narrow_house(*READ_ONLY))

    async with mounts.http(Mount.VOICE, NARROW_KEY) as http:
        hidden = await post(http, "tools/call", {"name": "act", "arguments": LIGHT_ON})
        invented = await post(http, "tools/call", {"name": INVENTED, "arguments": LIGHT_ON})

    assert hidden.status_code == invented.status_code
    assert hidden.json() == invented.json()


class _Forgetful(StaticClientDirectory):
    """A directory that authenticates a key and then no longer knows its client: a reload."""

    def get(self, client_id: ClientId) -> Client | None:
        return None


@pytest.mark.parametrize(
    ("mount", "key", "tool"), [(*KITCHEN[:2], "act"), (*LAPTOP[:2], "audit_tail")]
)
async def test_a_client_removed_after_authentication_sees_and_reaches_nothing(
    mount: Mount, key: str, tool: str
) -> None:
    mounts = Mounts(directory=_Forgetful(elm_clients(), FakeClock()))

    async with mounts.http(mount, key) as http:
        listing = await post(http, "tools/list", {})
        calling = await post(http, "tools/call", {"name": tool, "arguments": {}})

    assert listing.json()["result"]["tools"] == []
    assert calling.json()["error"] == {"code": -32602, "message": "Unknown tool"}
    _assert_denied_once(mounts, mount)
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    assert event.context == {"request_id": "request-1", "tool": tool}


@pytest.mark.parametrize("identity", [None, "retired-node", "laptop", "nobody"])
async def test_without_an_identity_this_mount_serves_there_are_no_tools(
    identity: str | None,
) -> None:
    # The handlers check again what the HTTP door already checked: no token at all (another
    # transport), a suspended client, a client of another kind, a client that does not exist.
    mounts = Mounts()
    call = types.CallToolRequestParams(name="act", arguments=LIGHT_ON)

    with as_client(identity) if identity else contextlib.nullcontext():
        listing = await handle(mounts.voice, "tools/list", types.PaginatedRequestParams())
        with pytest.raises(MCPError) as refusal:
            await handle(mounts.voice, "tools/call", call)

    assert listing.tools == []
    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown tool")
    _assert_denied_once(mounts, Mount.VOICE)

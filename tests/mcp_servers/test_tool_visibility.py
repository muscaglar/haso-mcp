"""What a key sees and reaches: the catalogue's tools with their documented schemas, default deny.

Default deny holds on BOTH paths: what a key's scopes do not open is not listed by `tools/list`
and does not exist for `tools/call`.
"""

from __future__ import annotations

import contextlib
import json

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from haso_house.domain import (
    ENTRY_POINTS,
    Client,
    ClientId,
    EntityRef,
    EntryPoint,
    Mount,
    Routine,
    RoutineId,
    Scope,
    tools_of,
)
from haso_house.ports import LogEvent, LogLevel, MetricName
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    FakeClock,
    StaticClientDirectory,
    elm_clients,
)
from haso_mcp.descriptions import TOOL_DESCRIPTIONS, tool_descriptions
from haso_mcp.schemas import TOOL_SCHEMAS
from tests.mcp_servers.harness import (
    ELM_ROUTINES,
    KEY_OF,
    LIGHT_ON,
    NARROW_KEY,
    VALID,
    Mounts,
    as_client,
    handle,
    narrow_house,
    post,
)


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
        assert tool.description == tool_descriptions(ELM_ROUTINES)[entry]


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


async def test_a_listing_is_a_copy_that_nobody_can_use_to_edit_the_catalogue() -> None:
    mounts = Mounts()

    with as_client("kitchen-node"):
        first = await handle(mounts.voice, "tools/list", types.PaginatedRequestParams())
        first.tools[1].input_schema["properties"].clear()
        second = await handle(mounts.voice, "tools/list", types.PaginatedRequestParams())

    assert second.tools[1].input_schema == dict(TOOL_SCHEMAS[EntryPoint.ACT])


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

    assert listed == ["find", "query", "weather", "location", "node_hello", "outbox_ack"]
    assert not any(ENTRY_POINTS[EntryPoint(name)].actuates for name in listed)


async def test_a_house_with_no_routine_lists_no_tool_to_run_one_and_answers_it_as_unknown() -> None:
    # A model that is shown `run_routine` calls it, with a routine it invented. With nothing to
    # run the tool is not there, for a full key too, and a call is answered like any invented name.
    with_routines, without = Mounts(), Mounts(routines=())

    async with with_routines.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        full = [tool.name for tool in (await client.list_tools()).tools]
    async with without.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        with pytest.raises(MCPError) as refusal:
            await client.call_tool("run_routine", VALID[EntryPoint.RUN_ROUTINE])

    assert "run_routine" in full
    assert listed == [name for name in full if name != "run_routine"]  # and nothing else moved
    assert (refusal.value.code, refusal.value.message, refusal.value.data) == (
        -32602,
        "Unknown tool",
        None,
    )
    _assert_denied_once(without, Mount.VOICE)


async def test_run_routine_names_each_routine_in_the_policys_order_and_nothing_else_of_it() -> None:
    # The server tells a model which routines exist, so that no client prompt has to list them
    # (and fall out of date): the id, and the owner's `about` where there is one. Never the
    # script, the tier or the sentence: those are the owner's business, not a model's.
    script = EntityRef("script", "script", "elm-unique-id-of-the-script")
    declared = (
        Routine(RoutineId("siesta"), script, "Rest well.", key_alone=True),
        Routine(RoutineId("goodnight"), script, "Sleep well.", about="lights out everywhere"),
        Routine(RoutineId("welcome_home"), script, "Welcome back."),
    )
    mounts = Mounts(routines=declared)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        listed = {tool.name: tool.description or "" for tool in (await client.list_tools()).tools}

    run = listed.pop("run_routine")
    assert run == (
        f"{TOOL_DESCRIPTIONS[EntryPoint.RUN_ROUTINE]} Routines: siesta; goodnight (lights out"
        " everywhere); welcome_home."
    )
    assert listed == {name: TOOL_DESCRIPTIONS[EntryPoint(name)] for name in listed}
    shown = run.removeprefix(TOOL_DESCRIPTIONS[EntryPoint.RUN_ROUTINE])
    for hidden in ("elm-unique", "script", "Rest", "Sleep", "Welcome", "key"):
        assert hidden not in shown
    # Only the list names a routine: a model told of one the house lacks would call it.
    assert "goodnight" not in tool_descriptions(declared[:1])[EntryPoint.RUN_ROUTINE]


async def test_with_no_weather_entity_in_policy_the_weather_tool_is_unknown_and_unlisted() -> None:
    with_weather, without = Mounts(), Mounts(weather=False)

    async with with_weather.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        full = [tool.name for tool in (await client.list_tools()).tools]
    async with without.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        with pytest.raises(MCPError) as refusal:
            await client.call_tool("weather", VALID[EntryPoint.WEATHER])

    assert "weather" in full
    assert listed == [name for name in full if name != "weather"]  # and nothing else moved
    assert (refusal.value.code, refusal.value.message, refusal.value.data) == (
        -32602,
        "Unknown tool",
        None,
    )
    _assert_denied_once(without, Mount.VOICE)


async def test_without_the_location_key_in_policy_the_location_tool_is_unknown_and_unlisted() -> (
    None
):
    with_location, without = Mounts(), Mounts(location=False)

    async with with_location.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        full = [tool.name for tool in (await client.list_tools()).tools]
    async with without.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        with pytest.raises(MCPError) as refusal:
            await client.call_tool("location", VALID[EntryPoint.LOCATION])

    assert "location" in full
    assert listed == [name for name in full if name != "location"]  # and nothing else moved
    assert (refusal.value.code, refusal.value.message, refusal.value.data) == (
        -32602,
        "Unknown tool",
        None,
    )
    _assert_denied_once(without, Mount.VOICE)


@pytest.mark.parametrize("tool", [EntryPoint.WEATHER, EntryPoint.LOCATION])
async def test_a_key_without_house_read_is_shown_no_read_and_cannot_call_one(
    tool: EntryPoint,
) -> None:
    mounts = Mounts(document=narrow_house(Scope.HOUSE_ACT, Scope.NODE_SELF))

    async with mounts.connect(Mount.VOICE, NARROW_KEY) as client:
        listed = [shown.name for shown in (await client.list_tools()).tools]
        with pytest.raises(MCPError) as refusal:
            await client.call_tool(tool.value, VALID[tool])

    assert not {"weather", "location", "find", "query"} & set(listed)
    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown tool")
    _assert_denied_once(mounts, Mount.VOICE)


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


STRANGERS = [
    *((Mount.VOICE, who) for who in (None, "retired-node", "laptop", "nobody")),
    *((Mount.OPERATOR, who) for who in (None, "kitchen-node")),
    *((Mount.HOUSEHOLD, who) for who in (None, "lounge-node")),
]
"""No token at all (another transport), a suspended client, a client of another kind or without
the scopes, a client that does not exist. One door decides for every mount, so everybody is tried
on one; each other mount is tried without a token and with the client most like its own."""


@pytest.mark.parametrize(("mount", "identity"), STRANGERS)
async def test_without_an_identity_the_mount_serves_there_are_no_tools(
    mount: Mount, identity: str | None
) -> None:
    # The handlers check again what the HTTP door already checked.
    mounts = Mounts()
    tool = tools_of(mount)[0].name
    call = types.CallToolRequestParams(name=tool.value, arguments=VALID[tool])

    with as_client(identity) if identity else contextlib.nullcontext():
        listing = await handle(mounts.server(mount), "tools/list", types.PaginatedRequestParams())
        with pytest.raises(MCPError) as refusal:
            await handle(mounts.server(mount), "tools/call", call)

    assert listing.tools == []
    assert (refusal.value.code, refusal.value.message) == (-32602, "Unknown tool")
    _assert_denied_once(mounts, mount)

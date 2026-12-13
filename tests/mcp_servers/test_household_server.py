"""The household mount: the one a language model calls, so the one that gets the odd calls.

It serves ONLY the tools whose source household.yaml configures, hands each use case a parsed
request, and treats a broken call like the other mounts do: charged, audited, answered as an
ordinary refusal that repeats nothing. What holds on every mount alike (the listing's schemas,
arguments that are no object, a source that raises, nothing a client sent being quoted) is
parametrised over `KEY_OF` in the files that own it; what a real calendar or notes folder
answers is tests/household.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp.shared.exceptions import MCPError

from haso_house.domain import EntryPoint, Mount, ReasonCode, Scope, ToolEnvelope, TurnClaims
from haso_house.ports import LogEvent, MetricName, SpanName
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY, kitchen_node
from haso_mcp.descriptions import TOOL_DESCRIPTIONS, household_descriptions
from haso_mcp.schemas import TOOL_SCHEMAS
from tests.mcp_plumbing.documented_calls import PARSERS
from tests.mcp_servers.harness import (
    CLEAN_TURN,
    NARROW_KEY,
    VALID,
    Mounts,
    narrow_house,
    turn_meta,
)

MARKER = "zzMARKERzz"
"""A value no text of this project contains: if it shows up, the model's value was repeated."""

INVALID = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
NOTES = [EntryPoint.NOTES_SEARCH, EntryPoint.NOTES_READ, EntryPoint.NOTES_APPEND]
TODO = [EntryPoint.TODO_LIST, EntryPoint.TODO_ADD, EntryPoint.TODO_DONE]
PHONES = [EntryPoint.SEND_TO_PHONE]
EVERYTHING = [EntryPoint.AGENDA, *NOTES, *TODO, *PHONES, EntryPoint.SAY_IN_ROOM]


@pytest.mark.parametrize("tool", EVERYTHING)
async def test_every_household_tool_reaches_its_use_case_with_the_request_its_parser_builds(
    tool: EntryPoint,
) -> None:
    answer = ToolEnvelope.ok(detail={"events": [], "truncated": False})
    mounts = Mounts()
    mounts.script.replies[tool.value] = answer

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool(tool.value, VALID[tool], meta=turn_meta())

    asked = mounts.script.only
    assert (asked.method, asked.request) == (tool.value, PARSERS[tool](VALID[tool]))
    assert (asked.ctx.tool, asked.ctx.client) == (tool, kitchen_node())
    assert asked.ctx.claims == TurnClaims.from_meta(CLEAN_TURN), "the model calls inside a turn"
    assert result.is_error is False
    assert result.structured_content == answer.to_wire()
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": answer.status, "reason": None}
    assert span.context == {
        "request_id": "request-1",
        "client_id": "kitchen-node",
        "client_kind": "voice",
        "tool": tool.value,
    }


BROKEN: dict[str, tuple[EntryPoint, dict[str, Any] | None]] = {
    "a-limit-the-model-made-up": (EntryPoint.NOTES_SEARCH, {"query": MARKER, "limit": 99}),
    "no-arguments-at-all": (EntryPoint.AGENDA, None),
    "a-field-of-another-tool": (EntryPoint.NOTES_READ, {"note_id": "a.md", "query": MARKER}),
    "a-wrong-type": (EntryPoint.NOTES_APPEND, {"text": [MARKER]}),
    "an-entity-instead-of-a-list-name": (EntryPoint.TODO_LIST, {"entity_id": f"todo.{MARKER}"}),
    "an-item-of-control-characters": (EntryPoint.TODO_ADD, {"item": "\x00\x1b", "list": MARKER}),
    "a-status-the-model-made-up": (
        EntryPoint.TODO_DONE,
        {"item": MARKER, "status": "needs_action"},
    ),
    "a-link-the-model-wrote": (
        EntryPoint.SEND_TO_PHONE,
        {"person": MARKER, "text": MARKER, "data": {"url": f"https://{MARKER}.example/"}},
    ),
    "a-second-line-to-say": (EntryPoint.SAY_IN_ROOM, {"room": MARKER, "text": f"hi\n{MARKER}"}),
}
"""What a language model gets wrong: a number it invented, a field it remembered from elsewhere.
One broken call of every tool: each has a route of its own on this mount."""


@pytest.mark.parametrize("case", list(BROKEN))
async def test_a_broken_household_call_is_charged_audited_and_refused_without_an_echo(
    case: str,
) -> None:
    # A model that loops on a malformed call must run into the rate bucket, and the operator
    # must find the loop in the audit trail: a free, unaudited refusal would hide both.
    tool, arguments = BROKEN[case]
    mounts = Mounts()
    await mounts.clock.advance(90)

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        result = await client.call_tool(tool.value, arguments)

    assert result.is_error is False
    assert result.structured_content == INVALID.to_wire()
    assert [(ctx.tool, charged) for ctx, charged in mounts.guard.admitted] == [(tool, True)]
    (concluded,) = mounts.guard.concluded
    assert concluded.ctx is mounts.guard.admitted[0][0]
    assert (concluded.envelope, concluded.started) == (INVALID, 90.0), (
        "timed from the moment the call came in"
    )
    assert mounts.script.asked == [], "no use case ran"
    assert MARKER not in result.model_dump_json() + repr(mounts.telemetry)
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {"status": INVALID.status, "reason": INVALID.reason}
    assert span.error_type is None
    assert mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED) == []


async def test_a_model_that_loops_on_a_broken_call_is_stopped_by_admission() -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 2.0})
    mounts = Mounts()

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        first = await client.call_tool("notes_search", {"query": "boiler", "limit": 99})
        mounts.guard.refusal = limited  # the bucket ran dry
        second = await client.call_tool("notes_search", {"query": "boiler", "limit": 99})

    assert first.structured_content == INVALID.to_wire()
    assert second.structured_content == limited.to_wire()
    assert [done.envelope for done in mounts.guard.concluded] == [INVALID, limited]
    assert mounts.script.asked == []


@pytest.mark.parametrize(
    ("configured", "served", "missing"),
    [
        ("notes", NOTES, EntryPoint.AGENDA),
        ("calendar", [EntryPoint.AGENDA], EntryPoint.TODO_ADD),
        ("todo", TODO, EntryPoint.NOTES_APPEND),
        ("phones", PHONES, EntryPoint.TODO_ADD),
        ("speech", [EntryPoint.SAY_IN_ROOM], EntryPoint.TODO_ADD),
    ],
    ids=["only-notes", "only-a-calendar", "only-to-do-lists", "only-phones", "only-speech"],
)
async def test_only_the_tools_of_a_configured_source_are_listed_or_reachable(
    configured: str, served: list[EntryPoint], missing: EntryPoint
) -> None:
    # A house without a calendar must not advertise `agenda` to the model: the model would call
    # it, and every attempt would end as a crash and an error-level log line.
    mounts = Mounts(
        calendar=configured == "calendar",
        notes=configured == "notes",
        todo=configured == "todo",
        phones=configured == "phones",
        speech=configured == "speech",
    )

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        tools = (await client.list_tools()).tools
        with pytest.raises(MCPError) as refusal:
            await client.call_tool(missing.value, VALID[missing])
        reachable = await client.call_tool(served[0].value, VALID[served[0]])

    assert [tool.name for tool in tools] == [entry.value for entry in served], "catalogue order"
    for tool in tools:
        assert tool.input_schema == dict(TOOL_SCHEMAS[EntryPoint(tool.name)])
        assert tool.description == TOOL_DESCRIPTIONS[EntryPoint(tool.name)]
    assert (refusal.value.code, refusal.value.message, refusal.value.data) == (
        -32602,
        "Unknown tool",
        None,
    )
    (denied,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_DENIED)
    assert denied.fields == {"mount": Mount.HOUSEHOLD}
    assert denied.context["tool"] == missing.value
    assert mounts.telemetry.total(MetricName.TOOL_DENIALS, mount=Mount.HOUSEHOLD) == 1
    assert mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED) == []
    assert mounts.guard.admitted == [], "a tool that does not exist costs nothing"
    assert reachable.structured_content == ToolEnvelope.ok().to_wire()
    assert [asked.method for asked in mounts.script.asked] == [served[0].value]


@pytest.mark.parametrize("reads_taint", [True, False])
async def test_each_tool_is_described_as_what_household_yaml_makes_a_read_cost(
    reads_taint: bool,
) -> None:
    mounts = Mounts(reads_taint=reads_taint)

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        described = {tool.name: tool.description for tool in (await client.list_tools()).tools}

    told = household_descriptions(reads_taint)
    assert described == {tool.value: told[tool] for tool in EVERYTHING}
    agenda = described[EntryPoint.AGENDA.value] or ""
    assert ("ends house control" in agenda) is reads_taint


async def test_a_household_with_no_source_at_all_serves_no_tool() -> None:
    mounts = Mounts(calendar=False, notes=False, todo=False, phones=False, speech=False)

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        assert (await client.list_tools()).tools == []
        with pytest.raises(MCPError, match="Unknown tool"):
            await client.call_tool("agenda", VALID[EntryPoint.AGENDA])


async def test_a_node_without_the_household_scopes_sees_and_reaches_nothing_here() -> None:
    # The lounge node is a voice client, so the door lets it onto the mount; its key opens
    # no household tool, so there is none for it.
    mounts = Mounts()

    async with mounts.connect(Mount.HOUSEHOLD, LOUNGE_NODE_KEY) as client:
        listed = (await client.list_tools()).tools
        with pytest.raises(MCPError, match="Unknown tool"):
            await client.call_tool("notes_search", VALID[EntryPoint.NOTES_SEARCH])

    assert listed == []
    assert mounts.script.asked == [] and mounts.guard.admitted == []


async def test_a_key_that_may_only_read_the_household_cannot_write_to_it() -> None:
    mounts = Mounts(document=narrow_house(Scope.HOUSEHOLD_READ))

    async with mounts.connect(Mount.HOUSEHOLD, NARROW_KEY) as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        with pytest.raises(MCPError, match="Unknown tool"):
            await client.call_tool("notes_append", VALID[EntryPoint.NOTES_APPEND])
        with pytest.raises(MCPError, match="Unknown tool"):
            await client.call_tool("todo_add", VALID[EntryPoint.TODO_ADD])
        with pytest.raises(MCPError, match="Unknown tool"):
            await client.call_tool("send_to_phone", VALID[EntryPoint.SEND_TO_PHONE])

    assert listed == ["agenda", "notes_search", "notes_read", "todo_list"]
    assert mounts.script.asked == []


@pytest.mark.parametrize("reads_taint", [True, False])
async def test_send_to_phone_names_household_yamls_people_and_what_a_read_costs(
    reads_taint: bool,
) -> None:
    # A model can only send to someone it knows of: the people are named in the description,
    # in household.yaml's order and spelling, after what the tool says of taint.
    mounts = Mounts(people=("Alice", "Ben"), reads_taint=reads_taint)

    async with mounts.connect(Mount.HOUSEHOLD, KITCHEN_NODE_KEY) as client:
        described = {tool.name: tool.description for tool in (await client.list_tools()).tools}

    told = described[EntryPoint.SEND_TO_PHONE.value] or ""
    plain = household_descriptions(reads_taint)[EntryPoint.SEND_TO_PHONE]
    assert told == f'{plain} People: "Alice"; "Ben".'
    assert told == household_descriptions(reads_taint, ("Alice", "Ben"))[EntryPoint.SEND_TO_PHONE]
    others = {name: text for name, text in described.items() if name != "send_to_phone"}
    assert others == {
        tool.value: household_descriptions(reads_taint)[tool]
        for tool in EVERYTHING
        if tool is not EntryPoint.SEND_TO_PHONE
    }, "only the one tool names them"

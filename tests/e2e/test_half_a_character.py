"""A text with half of a Unicode character in it, behind the real server.

JSON can write one, and Python reads it. Home Assistant cannot: it answers such a frame by closing
the connection, which is everybody's. One key could so take the house away from every client, and
the call that did it failed before its audit record was written.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from haso_house.domain import TURN_META_KEY, AuditKind, EntryPoint, RecogniseSentence
from haso_house.testing import KITCHEN_NODE_KEY, Elm
from tests.e2e.harness import MODERN, VOICE, Cottage, act, open_cottage, turn

HALF = "lights \ud800 off"


async def _call(cottage: Cottage, tool: str, arguments: Any, claims: Any) -> tuple[Any, Any]:
    """One `tools/call` as (status, reason). The body is ASCII, as a client writes such a text."""
    protocol: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    params = {"name": tool, "arguments": arguments, "_meta": protocol | {TURN_META_KEY: claims}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool,
    }
    async with cottage.http(KITCHEN_NODE_KEY) as http:
        response = await http.post(VOICE, content=json.dumps(body), headers=headers)
    envelope = response.json()["result"].get("structuredContent", {})
    return envelope.get("status"), envelope.get("reason")


@pytest.mark.parametrize(
    "broken",
    [{"text": HALF}, {"language": "en\udfff"}, {"language": "e" * 20_000}],
    ids=["text", "language", "a language of any length"],
)
async def test_a_sentence_home_assistant_cannot_read_is_refused_on_the_trail_and_never_sent(
    broken: dict[str, str],
) -> None:
    async with open_cottage() as cottage:
        sentence = {"text": "lights off", "idempotency_key": "turn-1"} | broken

        answered = await _call(cottage, "handle_utterance", sentence, turn())

        assert answered == ("refused", "invalid_arguments")
        (record,) = cottage.records(AuditKind.TOOL_CALL)
        assert (record.tool, record.reason) == (EntryPoint.HANDLE_UTTERANCE, "invalid_arguments")
        assert not any(isinstance(each, RecogniseSentence) for each in cottage.link.asked)


async def test_claims_that_hold_one_go_nowhere_and_cost_no_record() -> None:
    async with open_cottage() as cottage:
        claims = turn("s\ud800", transcript=HALF, sources=["web\ud800"])

        answered = await _call(cottage, "act", act("turn_on", ids=[Elm.kitchen_ceiling]), claims)

        assert answered == ("ok", None)
        (record,) = cottage.records(AuditKind.TOOL_CALL)
        assert record.session_id == "s\ud800"

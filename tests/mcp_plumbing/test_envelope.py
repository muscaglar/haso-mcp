"""The ToolEnvelope on the protocol: structured content, the same JSON as text, never an error.

What every status looks like on the wire goes through the real server in
tests/mcp_servers/test_answers.py.
"""

from __future__ import annotations

from mcp import types

from haso_house.domain import ToolEnvelope
from haso_mcp.envelope import to_call_result


def _text_of(result: types.CallToolResult) -> str:
    (block,) = result.content
    assert isinstance(block, types.TextContent)
    return block.text


def test_text_a_person_can_read_is_not_escaped_into_ascii() -> None:
    result = to_call_result(ToolEnvelope.ok(say="Heizung auf 21 °C gestellt."))

    assert "21 °C" in _text_of(result)

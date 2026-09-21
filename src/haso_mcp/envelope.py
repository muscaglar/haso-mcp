"""How a `ToolEnvelope` rides on MCP: as a tool result, or in `_meta` on a confirmation round."""

from __future__ import annotations

import json
from collections.abc import Mapping

from mcp import types

from haso_house.domain import ENVELOPE_META_KEY, JsonValue, ToolEnvelope


def to_call_result(envelope: ToolEnvelope) -> types.CallToolResult:
    """Wrap an envelope as a tool result; `is_error` is False for every status, refusals included.

    Raises `ValueError` when `detail` holds NaN or an infinity, which JSON cannot carry.
    """
    wire = _wire_of(envelope)
    text = json.dumps(wire, ensure_ascii=False, allow_nan=False)
    return types.CallToolResult(
        content=[types.TextContent(text=text)],
        structured_content=wire,
        is_error=False,
    )


def envelope_meta(envelope: ToolEnvelope) -> dict[str, JsonValue]:
    """Return the result `_meta` that carries an envelope on a confirmation round."""
    return {ENVELOPE_META_KEY: _wire_of(envelope)}


def _wire_of(envelope: ToolEnvelope) -> dict[str, JsonValue]:
    return {key: _plain(value) for key, value in envelope.to_wire().items()}


def _plain(value: JsonValue) -> JsonValue:
    """Copy a frozen domain value into plain dicts and lists, which `json` and the SDK accept."""
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, str) or value is None or isinstance(value, bool | int | float):
        return value
    return [_plain(item) for item in value]

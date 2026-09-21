"""The ToolEnvelope as MCP structured content.

Every tool on every mount answers with one `ToolEnvelope`. This module is the only place that
knows how that envelope rides on the protocol: as the structured content of a tool result, repeated
as JSON text for clients that only read text, or under `ENVELOPE_META_KEY` in the `_meta` of a
confirmation round, which has no tool result to carry it. docs/CONTRACTS.md section 1 fixes the
shape.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from mcp import types

from haso_house.domain.envelope import ENVELOPE_META_KEY, ToolEnvelope
from haso_house.domain.json_types import JsonValue


def to_call_result(envelope: ToolEnvelope) -> types.CallToolResult:
    """Wrap an envelope as the result of a tool call.

    `is_error` is False for EVERY status: a refusal is a normal result, because the client must be
    able to read `status` and speak `say`. The protocol's error flag is reserved for a crash of
    the server, which is not an envelope at all.

    Raises:
        ValueError: `detail` holds a number JSON cannot carry (NaN or an infinity). That is a bug
            in the use case that produced it, and is reported as one rather than sent.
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
    """Copy a JSON value into plain dicts and lists.

    Domain values are frozen (read-only mappings, tuples), which neither `json` nor the SDK's
    serialiser is promised to accept. The copy also means nothing the SDK does to a result can
    reach back into a domain value.
    """
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, str) or value is None or isinstance(value, bool | int | float):
        return value
    return [_plain(item) for item in value]

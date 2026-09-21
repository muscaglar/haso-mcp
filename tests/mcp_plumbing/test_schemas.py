"""The published input schemas: the contract document is the specification, word for word."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

# A hard dependency of the SDK, imported outright: a missing package must fail, not skip.
import jsonschema
import pytest
from mcp import types

from haso_house.domain import (
    ENTRY_POINTS,
    AckResult,
    ActionKind,
    EntryKind,
    EntryPoint,
    ListingKind,
    Mount,
    QueryKind,
    tools_of,
)
from haso_mcp.schemas import TOOL_DESCRIPTIONS, TOOL_SCHEMAS, input_schema
from tests.meta.source_scan import SRC, imported_modules

CONTRACTS = Path(__file__).resolve().parents[2] / "docs" / "CONTRACTS.md"
ALL_TOOLS = [spec.name for mount in Mount for spec in tools_of(mount)]
_TOOL_BLOCK = re.compile(r"^#### `(?P<tool>\w+)`[^\n]*\n(?P<body>.*?)(?=^#### |\Z)", re.M | re.S)
_JSON_BLOCK = re.compile(r"```json\n(?P<json>.*?)```", re.S)


def documented_voice_schemas() -> dict[str, object]:
    """The first JSON block under each tool heading of section 3.1 of docs/CONTRACTS.md."""
    text = CONTRACTS.read_text(encoding="utf-8")
    section = text[text.index("### 3.1 Mount") : text.index("### 3.2 Mount")]
    found: dict[str, object] = {}
    for block in _TOOL_BLOCK.finditer(section):
        schema = _JSON_BLOCK.search(block["body"])
        assert schema is not None, f"{block['tool']} has no schema in the document"
        found[block["tool"]] = json.loads(schema["json"])
    return found


def published(tool: EntryPoint) -> Any:
    """A tool's schema as the plain JSON a client receives."""
    return json.loads(json.dumps(dict(TOOL_SCHEMAS[tool])))


def test_the_document_prints_a_schema_for_exactly_the_voice_tools() -> None:
    assert list(documented_voice_schemas()) == [spec.name.value for spec in tools_of(Mount.VOICE)]


@pytest.mark.parametrize("tool", [spec.name for spec in tools_of(Mount.VOICE)])
def test_a_voice_schema_is_the_documented_one_word_for_word(tool: EntryPoint) -> None:
    assert TOOL_SCHEMAS[tool] == documented_voice_schemas()[tool.value]


def test_every_tool_of_both_mounts_has_a_schema_and_a_description() -> None:
    assert set(TOOL_SCHEMAS) == set(ALL_TOOLS)
    assert set(TOOL_DESCRIPTIONS) == set(ALL_TOOLS)
    assert all(len(TOOL_DESCRIPTIONS[tool].split()) >= 8 for tool in ALL_TOOLS)


def test_no_resource_and_no_hook_is_published_as_a_tool() -> None:
    not_tools = [name for name, spec in ENTRY_POINTS.items() if spec.kind is not EntryKind.TOOL]

    assert not_tools, "the catalogue lists resources and the announce hook too"
    assert not set(not_tools) & set(TOOL_SCHEMAS)
    assert not set(not_tools) & set(TOOL_DESCRIPTIONS)


@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_every_object_in_a_schema_is_closed(tool: EntryPoint) -> None:
    def objects(node: object) -> list[dict[str, object]]:
        if isinstance(node, dict):
            schema = cast("dict[str, object]", node)
            here = [schema] if schema.get("type") == "object" else []
            return here + [found for child in schema.values() for found in objects(child)]
        if isinstance(node, list):
            return [found for child in cast("list[object]", node) for found in objects(child)]
        return []

    found = objects(dict(TOOL_SCHEMAS[tool]))

    assert found, "a tool's arguments are an object"
    assert all(schema["additionalProperties"] is False for schema in found)


@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_a_schema_is_valid_json_schema_and_plain_json(tool: EntryPoint) -> None:
    schema = json.loads(json.dumps(dict(TOOL_SCHEMAS[tool])))
    validator: Any = jsonschema.Draft202012Validator

    validator.check_schema(schema)
    assert schema == TOOL_SCHEMAS[tool]


@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_the_sdk_publishes_a_schema_unchanged(tool: EntryPoint) -> None:
    listed = types.Tool(
        name=tool.value, description=TOOL_DESCRIPTIONS[tool], input_schema=input_schema(tool)
    )

    wire = listed.model_dump(by_alias=True, exclude_none=True, mode="json")

    assert wire["inputSchema"] == TOOL_SCHEMAS[tool]
    assert "outputSchema" not in wire, "every tool answers with the same envelope"


def test_no_schema_mirrors_an_argument_into_a_request_header() -> None:
    # The SDK copies a property annotated `x-mcp-header` into an `Mcp-Param-*` header, where a
    # proxy or an access log would see it. Nothing a person said may travel that way.
    assert "x-mcp-header" not in json.dumps({t.value: dict(s) for t, s in TOOL_SCHEMAS.items()})


def test_the_published_vocabularies_are_the_ones_the_parsers_accept() -> None:
    act = published(EntryPoint.ACT)["properties"]
    explained = published(EntryPoint.POLICY_EXPLAIN)["properties"]["action"]["properties"]

    assert act["action"] == {"enum": [kind.value for kind in ActionKind]}
    assert explained["action"] == act["action"]
    assert explained["targets"] == act["targets"]
    assert published(EntryPoint.QUERY)["properties"]["kind"] == {
        "enum": [kind.value for kind in QueryKind]
    }
    assert published(EntryPoint.OUTBOX_ACK)["properties"]["result"] == {
        "enum": [result.value for result in AckResult]
    }
    assert published(EntryPoint.REGISTRY_LIST)["properties"]["kind"] == {
        "enum": [kind.value for kind in ListingKind]
    }


def test_the_operator_schemas_follow_the_documented_table() -> None:
    entity_id = {"type": "string", "pattern": r"^[a-z0-9_]+\.[a-z0-9_]+$"}
    rows = {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}
    history = {
        "type": "object",
        "required": ["entity_ids"],
        "additionalProperties": False,
        "properties": {
            "entity_ids": {"type": "array", "minItems": 1, "maxItems": 8, "items": entity_id},
            "period_hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24},
        },
    }
    tail = {"type": "object", "additionalProperties": False, "properties": {"limit": rows}}

    assert TOOL_SCHEMAS[EntryPoint.HISTORY] == history
    assert TOOL_SCHEMAS[EntryPoint.LOGBOOK] == history
    assert TOOL_SCHEMAS[EntryPoint.SYSTEM_LOG] == tail
    assert TOOL_SCHEMAS[EntryPoint.AUDIT_TAIL] == tail
    assert TOOL_SCHEMAS[EntryPoint.ENTITY_GET] == {
        "type": "object",
        "required": ["entity_id"],
        "additionalProperties": False,
        "properties": {"entity_id": entity_id},
    }
    assert TOOL_SCHEMAS[EntryPoint.REGISTRY_LIST] == {
        "type": "object",
        "required": ["kind"],
        "additionalProperties": False,
        "properties": {
            "kind": {"enum": ["entities", "areas", "clients"]},
            "area": {"type": "string"},
            "domain": {"type": "string"},
            "limit": rows,
        },
    }
    explain = published(EntryPoint.POLICY_EXPLAIN)
    assert explain["required"] == ["client"]
    assert explain["oneOf"] == [{"required": ["utterance"]}, {"required": ["action"]}]
    assert sorted(explain["properties"]) == ["action", "client", "language", "utterance"]
    assert explain["properties"]["utterance"] == {
        "type": "string",
        "minLength": 1,
        "maxLength": 500,
    }


def _containers(node: object) -> list[object]:
    """Every object and array inside a JSON value, the value itself included."""
    if isinstance(node, dict):
        children = list(cast("dict[str, object]", node).values())
    elif isinstance(node, list):
        children = cast("list[object]", node)
    else:
        return []
    return [node, *(found for child in children for found in _containers(child))]


@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_what_a_server_is_handed_is_a_deep_copy_it_may_edit(tool: EntryPoint) -> None:
    before = published(tool)
    handed = input_schema(tool)
    listed = types.Tool(name=tool.value, input_schema=handed)

    assert handed == TOOL_SCHEMAS[tool] and type(handed) is dict
    ours = {id(node) for node in _containers(dict(TOOL_SCHEMAS[tool]))}
    assert not ours & {id(node) for node in _containers(handed)}
    assert not ours & {id(node) for node in _containers(listed.input_schema)}

    # A consumer strips a harness-filled field, rewrites a description, empties a list...
    for node in _containers(listed.input_schema):
        cast("Any", node).clear()

    assert published(tool) == before == input_schema(tool)


def test_the_catalogue_cannot_be_edited_by_a_consumer() -> None:
    schemas = cast("dict[EntryPoint, Any]", TOOL_SCHEMAS)
    descriptions = cast("dict[EntryPoint, str]", TOOL_DESCRIPTIONS)

    with pytest.raises(TypeError):
        schemas[EntryPoint.ACT] = {}
    with pytest.raises(TypeError):
        schemas[EntryPoint.ACT]["required"] = []
    with pytest.raises(TypeError):
        descriptions[EntryPoint.ACT] = "anything"
    with pytest.raises(KeyError):
        input_schema(EntryPoint.RESOURCE_OUTBOX)


@pytest.mark.parametrize(
    "module", ["schemas.py", "arguments.py", "config/models.py", "config/loader.py"]
)
def test_the_pure_half_of_the_adapter_imports_neither_the_sdk_nor_a_web_framework(
    module: str,
) -> None:
    # No import-linter contract says this, and it is what keeps an SDK break to a weekend: what
    # is published, what is parsed and what is configured do not know the protocol library.
    source = (SRC / "haso_mcp" / module).read_text(encoding="utf-8")
    roots = {name.partition(".")[0] for name in imported_modules(source)}

    assert not roots & {"mcp", "mcp_types", "starlette", "sse_starlette", "uvicorn", "httpx2"}

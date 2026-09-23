"""The published input schemas: the contract document is the specification, word for word."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, cast

# A hard dependency of the SDK, imported outright: a missing package must fail, not skip.
import jsonschema
import pytest
from mcp import types

from haso_house.domain import EntryPoint, InvalidValueError, Mount, tools_of
from haso_mcp.schemas import TOOL_DESCRIPTIONS, TOOL_SCHEMAS, input_schema
from tests.mcp_plumbing.documented_calls import CALLS, PARSERS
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


def test_every_object_in_every_schema_is_closed() -> None:
    def objects(node: object) -> list[dict[str, object]]:
        if isinstance(node, dict):
            schema = cast("dict[str, object]", node)
            here = [schema] if schema.get("type") == "object" else []
            return here + [found for child in schema.values() for found in objects(child)]
        if isinstance(node, list):
            return [found for child in cast("list[object]", node) for found in objects(child)]
        return []

    for tool in ALL_TOOLS:
        found = objects(dict(TOOL_SCHEMAS[tool]))

        assert found, f"{tool.value}: a tool's arguments are an object"
        left_open = [schema for schema in found if schema.get("additionalProperties") is not False]
        assert not left_open, f"{tool.value} publishes an object that takes any key"


def test_every_schema_is_valid_json_schema_and_plain_json() -> None:
    validator: Any = jsonschema.Draft202012Validator

    for tool in ALL_TOOLS:
        schema = published(tool)

        validator.check_schema(schema)
        assert schema == TOOL_SCHEMAS[tool], f"{tool.value} holds what JSON cannot carry"


def _vocabularies(
    schema: Any, path: tuple[str, ...] = ()
) -> list[tuple[tuple[str, ...], list[str]]]:
    """Every property of a published schema that is a closed vocabulary: its path and its words."""
    found: list[tuple[tuple[str, ...], list[str]]] = []
    for name, child in schema.get("properties", {}).items():
        if "enum" in child:
            found.append(((*path, name), child["enum"]))
        found.extend(_vocabularies(child, (*path, name)))
    return found


VOCABULARIES = [
    (label, tool, call, path, words)
    for label, tool, call in CALLS
    for path, words in _vocabularies(published(tool))
    if path[0] in call
]


def test_every_closed_vocabulary_any_tool_publishes_is_put_to_its_parser() -> None:
    swept = {(tool, path) for _, tool, _, path, _ in VOCABULARIES}

    assert swept == {(t, path) for t in ALL_TOOLS for path, _ in _vocabularies(published(t))}
    assert len(swept) >= 6, "act, query, outbox_ack, registry_list, policy_explain and agenda"


@pytest.mark.parametrize(
    ("tool", "call", "path", "words"),
    [case[1:] for case in VOCABULARIES],
    ids=[f"{case[0]}:{'.'.join(case[3])}" for case in VOCABULARIES],
)
def test_the_published_vocabularies_are_the_ones_the_parsers_accept(
    tool: EntryPoint, call: dict[str, Any], path: tuple[str, ...], words: list[str]
) -> None:
    # A word a client was promised and the parser refuses is a tool that cannot be called; a
    # word the parser takes and the schema hides is one no client was ever told about.
    def asked_with(word: str) -> dict[str, Any]:
        changed = copy.deepcopy(call)
        node = changed
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = word
        return changed

    for word in words:
        built = PARSERS[tool](asked_with(word))
        assert f": {word!r}>" in repr(built), f"{word} was let in but not as that member"
    for stranger in ("zz_not_a_word", words[0].upper(), f"{words[0]} "):
        with pytest.raises(InvalidValueError, match="must be one of"):
            PARSERS[tool](asked_with(stranger))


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


@pytest.mark.parametrize("tool", [EntryPoint.ACT, EntryPoint.POLICY_EXPLAIN])
def test_what_a_server_is_handed_is_a_deep_copy_it_may_edit(tool: EntryPoint) -> None:
    # One function copies every schema; these two are the ones nested deepest.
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

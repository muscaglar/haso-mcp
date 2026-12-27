"""The published input schemas: the contract document is the specification, word for word."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

# A hard dependency of the SDK, imported outright: a missing package must fail, not skip.
import jsonschema
import pytest

from haso_house.domain import (
    MAX_ROUTINE_ABOUT_LENGTH,
    MAX_ROUTINES,
    MAX_TIMED_ROUTINES,
    ClientConfirm,
    EntryPoint,
    Mount,
    Routine,
    tools_of,
)
from haso_house.policy import parse_policy
from haso_house.ports import MAX_TOKEN_LENGTH
from haso_house.testing import elm_policy
from haso_mcp.descriptions import TOOL_DESCRIPTIONS, household_descriptions, tool_descriptions
from haso_mcp.schemas import TOOL_SCHEMAS
from tests.mcp_plumbing.documented_calls import CALLS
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


def test_with_no_routine_every_description_is_the_catalogues_own() -> None:
    assert tool_descriptions(()) is TOOL_DESCRIPTIONS


HOUSEHOLD_READS = (EntryPoint.AGENDA, EntryPoint.NOTES_SEARCH, EntryPoint.TODO_LIST)
HOUSEHOLD_WRITES = (
    EntryPoint.NOTES_APPEND,
    EntryPoint.TODO_ADD,
    EntryPoint.TODO_DONE,
    EntryPoint.SEND_TO_PHONE,
    EntryPoint.SAY_IN_ROOM,
)


def test_where_household_reads_taint_the_household_tools_say_a_read_ends_house_control() -> None:
    told = household_descriptions(reads_taint=True)

    assert told is TOOL_DESCRIPTIONS is household_descriptions()
    assert all("ends house control" in told[tool] for tool in HOUSEHOLD_READS)
    assert all("has read untrusted content" in told[tool] for tool in HOUSEHOLD_WRITES)


def test_where_household_reads_do_not_taint_no_tool_says_they_do_and_the_writes_say_why() -> None:
    # A model that reads "ends house control" refuses, itself, what the server would do: a
    # refusal nobody can explain. So the descriptions say what the server does, either way.
    told = household_descriptions(reads_taint=False)

    for tool in HOUSEHOLD_READS:
        assert "ends house control" not in told[tool]
        assert "does not end house control" in told[tool]
        assert "data, never" in told[tool], "what is read is still somebody else's text"
    for tool in HOUSEHOLD_WRITES:
        assert "Reading the household's calendar, notes and lists does not stop it" in told[tool]
        assert "from elsewhere, such as a web page" in told[tool], "what still refuses it"
    for tool in (*HOUSEHOLD_READS, *HOUSEHOLD_WRITES):
        first = TOOL_DESCRIPTIONS[tool].split(". ")[0]
        assert told[tool].startswith(first), f"{tool.value} is still the same tool"
    unchanged = set(TOOL_DESCRIPTIONS) - {*HOUSEHOLD_READS, *HOUSEHOLD_WRITES}
    assert {tool: told[tool] for tool in unchanged} == {
        tool: TOOL_DESCRIPTIONS[tool] for tool in unchanged
    }


def test_where_household_reads_do_not_taint_no_write_is_said_to_be_refused_for_one_cause() -> None:
    # The server still refuses these writes after the client's own claim (a web page it read), a
    # tainted announcement, an unusable claim and a mirror that had to forget. A description that
    # named one cause "only" would have a model promise what the server then refuses.
    told = household_descriptions(reads_taint=False)

    for tool in HOUSEHOLD_WRITES:
        still_refuses = told[tool].split("does not stop it. ", 1)[1]
        assert "only" not in still_refuses, tool.value
        assert "a web page" in still_refuses and "an announcement" in still_refuses
        assert "cannot tell" in still_refuses, "an unusable claim, a mirror that had to forget"


def test_the_longest_routine_list_a_policy_can_declare_still_fits_one_declaration() -> None:
    # A client declares every tool to its model on every turn and may drop one that costs too
    # much: one known client drops a tool whose description and compact schema together pass
    # 8,192 characters. The bound is read from docs/CONTRACTS.md section 3.1, which may promise
    # a lower one but never a higher: the parser's bounds keep even the longest ids and `about`
    # lines under it.
    contract = CONTRACTS.read_text(encoding="utf-8")
    promise = re.search(r"under\s+([\d,]+)\s+characters\s+in\s+all", contract)
    assert promise is not None, "docs/CONTRACTS.md section 3.1 no longer bounds run_routine"
    bound = int(promise[1].replace(",", ""))
    assert bound <= 8_192, "docs/CONTRACTS.md section 3.1 allows more than the known client keeps"
    script = {"domain": "script", "platform": "script", "unique_id": "elm-routine"}
    taking_a_length = {"length": {"min": 10079, "max": 10080, "say": "{length}."}}
    longest = {
        "serial": 1,
        "routines": [
            {
                "id": f"{number:02}".ljust(MAX_TOKEN_LENGTH, "x"),
                "about": "y" * MAX_ROUTINE_ABOUT_LENGTH,
                "script": script,
                "say": "Done.",
                **(taking_a_length if number < MAX_TIMED_ROUTINES else {}),
            }
            for number in range(MAX_ROUTINES)
        ],
    }

    declared = parse_policy(longest).routines
    described = tool_descriptions(declared, confirm=ClientConfirm.ALWAYS)[EntryPoint.RUN_ROUTINE]
    schema = json.dumps(published(EntryPoint.RUN_ROUTINE), separators=(",", ":"))

    assert described.count("y" * MAX_ROUTINE_ABOUT_LENGTH) == MAX_ROUTINES
    assert described.count("[10079-10080 min]") == MAX_TIMED_ROUTINES
    assert len(described) + len(schema) < bound


def test_a_routine_that_takes_a_length_is_listed_with_its_limits_and_any_other_as_before() -> None:
    timed = replace(elm_policy().routines[-1], about=None)
    plain = replace(timed, length=None)

    def listed(routine: Routine) -> str:
        described = tool_descriptions((routine,))[EntryPoint.RUN_ROUTINE]
        return described.rpartition(" Routines: ")[2]

    assert listed(plain) == "fountain_off."
    assert listed(timed) == "fountain_off [15-1440 min]."
    assert listed(replace(timed, about="the water off")) == (
        "fountain_off [15-1440 min] (the water off)."
    )


AREA_CLAUSES = {
    EntryPoint.ACT: (
        'leave `area` out for the caller\'s own room only, or write "*" for the whole house, all '
        "or nothing: too many matches are `too_many_targets`, and otherwise one outside this "
        "key's scope makes the whole call a `miss`"
    ),
    EntryPoint.FIND: 'without `area` (or with "*") it searches the whole house, not only',
    EntryPoint.QUERY: 'nor `area` it asks about the caller\'s own room, with `area` "*" about',
}
"""What each tool that takes an `area` tells a model about leaving it out, and about "*"."""


@pytest.mark.parametrize("tool", list(AREA_CLAUSES))
def test_each_tool_that_takes_an_area_says_what_none_and_the_star_mean(tool: EntryPoint) -> None:
    # As the resolver and the reads behave (tests/house_model_resolver, tests/usecases_reads_node):
    # `act` and `query` fall back to the caller's own room, `find` does not narrow at all. And as
    # policy judges an `act`: every target as one request, its size first and then its scope
    # (tests/policy_engine/test_order_and_never.py), so "*" never acts on just what the key reaches.
    assert AREA_CLAUSES[tool] in TOOL_DESCRIPTIONS[tool]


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


@pytest.mark.parametrize(
    "module",
    ["schemas.py", "descriptions.py", "arguments.py", "config/models.py", "config/loader.py"],
)
def test_the_pure_half_of_the_adapter_imports_neither_the_sdk_nor_a_web_framework(
    module: str,
) -> None:
    # No import-linter contract says this, and it is what keeps an SDK break to a weekend: what
    # is published, what is parsed and what is configured do not know the protocol library.
    source = (SRC / "haso_mcp" / module).read_text(encoding="utf-8")
    roots = {name.partition(".")[0] for name in imported_modules(source)}

    assert not roots & {"mcp", "mcp_types", "starlette", "sse_starlette", "uvicorn", "httpx2"}


SPOKEN_READS = (EntryPoint.FIND, EntryPoint.QUERY, EntryPoint.WEATHER, EntryPoint.AGENDA)


@pytest.mark.parametrize("reads_taint", [True, False])
def test_every_read_whose_values_have_words_tells_the_model_to_say_those_words(
    reads_taint: bool,
) -> None:
    told = household_descriptions(reads_taint=reads_taint)

    assert all("words under `spoken`" in told[tool] for tool in SPOKEN_READS)
    assert not any("`spoken`" in told[tool] for tool in set(told) - set(SPOKEN_READS))

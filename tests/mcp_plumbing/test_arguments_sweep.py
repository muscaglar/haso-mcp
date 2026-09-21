"""Every tool, every field, one thing wrong at a time: what a refusal may say, and what is let in.

The sweep breaks each documented call in every way `broken_variants` knows (a field removed, a
field replaced by nineteen wrong values, a key too many at every level) and holds each parser to
three rules: it refuses with `InvalidValueError` and nothing else, the refusal never repeats what
the client wrote, and it never lets in a call the PUBLISHED schema would refuse. A second sweep
smuggles in fields that OTHER tools publish, which is how a closed object is most likely to open.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# `jsonschema` is a hard dependency of the SDK. It is imported outright: were it ever missing,
# the only check that holds the hand-written parsers to the document must fail, not skip.
import jsonschema
import pytest

from haso_house.domain.entry_points import EntryPoint, Mount, tools_of
from haso_house.domain.errors import InvalidValueError
from haso_mcp.schemas import TOOL_SCHEMAS, input_schema
from tests.mcp_plumbing.documented_calls import (
    CALLS,
    MARKER,
    PARSERS,
    Arguments,
    broken_variants,
    smuggled_variants,
)

ALL_TOOLS = [spec.name for mount in Mount for spec in tools_of(mount)]
every_documented_call = pytest.mark.parametrize(
    ("tool", "example"), [call[1:] for call in CALLS], ids=[call[0] for call in CALLS]
)


def _outcome(tool: EntryPoint, arguments: Mapping[str, object]) -> InvalidValueError | None:
    """Parse, and return the refusal (None when the call was let in). Anything else is a bug."""
    try:
        PARSERS[tool](arguments)
    except InvalidValueError as refusal:
        return refusal
    return None


def _breaks_the_schema(tool: EntryPoint, arguments: Arguments) -> bool:
    validator: Any = jsonschema.Draft202012Validator(input_schema(tool))
    return not validator.is_valid(arguments)


def test_every_tool_has_a_parser_and_a_documented_call() -> None:
    assert set(PARSERS) == {tool for _, tool, _ in CALLS} == set(ALL_TOOLS)


def test_the_documented_calls_cover_every_published_property() -> None:
    # A property no documented call uses is a property the sweeps never break.
    for tool in ALL_TOOLS:
        used = {key for _, owner, call in CALLS if owner is tool for key in call}
        assert used == set(input_schema(tool)["properties"]), tool.value  # type: ignore[arg-type]


@every_documented_call
def test_the_documented_call_is_let_in(tool: EntryPoint, example: Arguments) -> None:
    assert _outcome(tool, example) is None
    assert not _breaks_the_schema(tool, example)


@every_documented_call
def test_a_refusal_never_repeats_what_the_client_wrote(
    tool: EntryPoint, example: Arguments
) -> None:
    refusals = 0
    for label, arguments in broken_variants(example):
        refusal = _outcome(tool, arguments)
        if refusal is None:
            continue
        refusals += 1
        said = f"{refusal} {refusal!r} {refusal.args}"
        assert MARKER.lower() not in said.lower(), f"{tool.value}: {label} echoed a value"
        # Nor may the value hide in a chained error, which a traceback or a logger would print.
        assert refusal.__cause__ is None, label
        assert refusal.__context__ is None, label

    assert refusals > 10, "the sweep broke nothing: it is not testing anything"


@every_documented_call
def test_a_removed_required_field_and_an_unknown_key_are_always_refused(
    tool: EntryPoint, example: Arguments
) -> None:
    schema = TOOL_SCHEMAS[tool]
    for label, arguments in broken_variants(example):
        if label.endswith("plus an unknown key"):
            assert _outcome(tool, arguments) is not None, f"{tool.value}: {label} was let in"
    for required in schema.get("required", ()):  # type: ignore[union-attr]  # a list of names
        arguments = {key: value for key, value in example.items() if key != required}
        refusal = _outcome(tool, arguments)
        assert refusal is not None and f"arguments.{required} is required" in str(refusal)


@every_documented_call
def test_a_field_that_only_another_tool_publishes_is_refused(
    tool: EntryPoint, example: Arguments
) -> None:
    # The caller's area, identity and session never come from an argument. What guards that is
    # each parser's closed list of keys, so every key some OTHER tool accepts is tried on this one.
    tried = 0
    for label, arguments in smuggled_variants(tool, example):
        tried += 1
        refusal = _outcome(tool, arguments)
        assert refusal is not None, f"{tool.value}: {label} was let in"
        assert "accepts only" in str(refusal), (
            f"{tool.value}: {label} was refused for another reason"
        )

    assert tried > 50, "nothing was smuggled: the sweep is not testing anything"


@every_documented_call
def test_nothing_the_published_schema_refuses_is_let_in(
    tool: EntryPoint, example: Arguments
) -> None:
    # The server validates by hand, so the hand-written checks are held against the document:
    # a parser may be stricter than the schema (a domain invariant), never laxer.
    for label, arguments in broken_variants(example):
        if _outcome(tool, arguments) is None:
            assert not _breaks_the_schema(tool, arguments), f"{tool.value}: {label} is let in"


def test_the_sweep_also_produces_calls_that_are_let_in() -> None:
    # Otherwise "nothing the schema refuses is let in" would hold for a parser that refuses all.
    let_in = sum(
        _outcome(tool, arguments) is None
        for _, tool, example in CALLS
        for _, arguments in broken_variants(example)
    )

    assert let_in > 50

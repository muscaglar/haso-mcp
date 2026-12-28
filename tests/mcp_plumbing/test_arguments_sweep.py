"""Every tool, every field, one thing wrong at a time: what is refused, and what is let in.

The sweep breaks each documented call in every way `broken_variants` knows (a field removed, a
field replaced by nineteen wrong values, a key too many at every level) and holds each parser to
two rules: it refuses with `InvalidValueError` and nothing else, and it never lets in a call the
PUBLISHED schema would refuse. A second sweep smuggles in fields that OTHER tools publish, which
is how a closed object is most likely to open. That no answer and no log line repeats what a
client wrote is held through the real servers: tests/mcp_servers/test_answers.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# `jsonschema` is a hard dependency of the SDK. It is imported outright: were it ever missing,
# the only check that holds the hand-written parsers to the document must fail, not skip.
import jsonschema
import pytest

from haso_house.domain import EntryPoint, InvalidValueError, Mount, tools_of
from haso_mcp.schemas import input_schema
from tests.mcp_plumbing.documented_calls import (
    CALLS,
    PARSERS,
    Arguments,
    broken_variants,
    half_character_variants,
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
    # a parser may be stricter than the schema (a domain invariant), never laxer. Every schema
    # is closed and names its required fields, so a field gone and a key too many end here too.
    for label, arguments in broken_variants(example):
        if _outcome(tool, arguments) is None:
            assert not _breaks_the_schema(tool, arguments), f"{tool.value}: {label} is let in"


@every_documented_call
def test_no_text_with_half_a_character_is_let_in(tool: EntryPoint, example: Arguments) -> None:
    # Home Assistant answers a frame that holds one by closing the connection of everybody.
    for label, arguments in half_character_variants(example):
        refusal = _outcome(tool, arguments)
        assert refusal is not None, f"{tool.value}: {label} was let in"
        str(refusal).encode()  # and the refusal, which can be logged, does not hold it

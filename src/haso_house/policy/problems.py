"""How a policy.yaml that cannot load is told: a path and a fixed phrase, never the file's words.

A validator's error is read by its CODE alone, never by its message or its input, and a key the
file should not have is not repeated either. So every `PolicyDocumentError` is safe to log.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType

from pydantic import BaseModel, ValidationError

from haso_house.domain import (
    MAX_PLACE_LENGTH,
    MAX_ROUTINE_ABOUT_LENGTH,
    MAX_ROUTINE_PHRASE_LENGTH,
    HasoError,
)
from haso_house.ports import MAX_TOKEN_LENGTH

ROOT = "policy"
"""The path of the file itself, for a problem of no one key."""

_UNKNOWN_KEY_CODES = ("extra_forbidden", "invalid_key")
_PROBLEMS: Mapping[str, str] = MappingProxyType(
    {
        "missing": "is required",
        "model_type": "must be a mapping",
        "list_type": "must be a list",
        "string_type": "must be text (quote it if it looks like a number)",
        "int_type": "must be a whole number",
        "float_type": "must be a number",
        "bool_type": "must be true or false",
        "finite_number": "must be a finite number",
        "string_too_short": "must not be empty",
        "not_a_name": "must be a lower-case identifier of a-z 0-9 _ (not an entity id)",
        "not_an_id": f"must be 1 to {MAX_TOKEN_LENGTH} of A-Z a-z 0-9 . _ + -",
        "not_one_line": f"must be one printable line of 1 to {MAX_ROUTINE_ABOUT_LENGTH} characters",
        "not_a_phrase": (
            f"must be one printable line of 1 to {MAX_ROUTINE_PHRASE_LENGTH} characters,"
            " with a letter or a digit"
        ),
        "not_a_question": (
            f"must be one printable line of 1 to {MAX_ROUTINE_ABOUT_LENGTH} characters,"
            " with a letter or a digit"
        ),
        "not_a_timed_phrase": (
            "must hold {length} exactly once, a letter or a digit beside it, and no other brace"
        ),
        "not_a_length_reply": "must hold no brace but those of {until} and {length}",
        "not_a_place": (
            f"must be one printable line of 1 to {MAX_PLACE_LENGTH} characters,"
            " one space between words and none at either end"
        ),
        "bare_key": "has nothing after it: write its value, or leave the key out",
        "bare_section": "must be a mapping: write `{}` to take the defaults, or leave the key out",
    }
)
"""What is wrong, by the validator's error CODE. Its message and the input are never read."""


class PolicyDocumentError(HasoError):
    """policy.yaml is not a valid policy document.

    The message is `<path>: <problem>` (`clamps[0].max: must not be below min`), made of known
    key names, list positions and fixed phrases, never of what the file held: safe to log.
    """

    def __init__(self, path: str, problem: str) -> None:
        super().__init__(f"{path}: {problem}")
        self.path = path
        self.problem = problem


def first_problem(
    error: ValidationError, sections: Mapping[tuple[str, ...], type[BaseModel]]
) -> PolicyDocumentError:
    """The one problem of `error` to report, worded from its code and path alone.

    `sections` says which model sits where, by the key names on the way to it, so that a key the
    file should not have is answered with the keys its section DOES know.
    """
    details = error.errors(include_url=False, include_context=False, include_input=False)
    # A misspelt key is usually WHY another key is missing, so an unknown key is reported first.
    unknown = [detail for detail in details if detail["type"] in _UNKNOWN_KEY_CODES]
    if unknown:
        return _unknown_key(unknown[0]["loc"][:-1], sections)
    first = details[0]
    return PolicyDocumentError(_path(first["loc"]), _PROBLEMS.get(first["type"], "is not valid"))


def _unknown_key(
    section: Sequence[int | str], sections: Mapping[tuple[str, ...], type[BaseModel]]
) -> PolicyDocumentError:
    # The key is the file's own words and is never repeated, however much it looks like a key:
    # a slip of indentation puts a unique id there. The keys the section DOES know are named.
    problem = "has a key this file does not know"
    model = sections.get(tuple(part for part in section if isinstance(part, str)))
    if model is not None:
        known = ", ".join(field.alias or name for name, field in model.model_fields.items())
        problem = f"{problem} (it knows: {known})"
    return PolicyDocumentError(_path(section), problem)


def _path(location: Sequence[int | str]) -> str:
    parts = [f"[{part}]" if isinstance(part, int) else f".{part}" for part in location]
    return "".join(parts).removeprefix(".") or ROOT

"""One valid policy file, a way to break exactly one thing in it, and the no-echo assertion.

The file is salted with a marker in every free-text value. Where a test breaks a value that is
text it uses the marker, and where it adds a key it uses the key-shaped marker, so a parser that
ever repeated what the file said, as a value OR as a key, fails the test that fed it.
"""

from __future__ import annotations

import traceback
from typing import Any

import pytest

from haso_house.domain import HasoError
from haso_house.policy import PolicyDocumentError, parse_policy

SECRET = "s3cr3t-do-not-echo"
SECRET_KEY = "s3cr3t_do_not_echo"
"""Shaped like any key of the file (a short identifier), which is what a slipped unique id is."""

REMOVED = object()


def valid_file() -> dict[str, Any]:
    """A policy file that uses every section, with the marker wherever text is free."""
    return {
        "serial": 4,
        "never": [
            {"id": "elm.pin", "domain": "light", "platform": "intercom", "unique_id": SECRET}
        ],
        "clamps": [
            {
                "id": "elm.heating",
                "action": "set_temperature",
                "min": 16,
                "max": 21,
                "stated_max": 23,
                "entity": {"domain": "climate", "platform": "demo", "unique_id": SECRET},
            }
        ],
        "routines": [
            {
                "id": "goodnight",
                "script": {"domain": "script", "platform": "script", "unique_id": SECRET},
                "say": SECRET,
                "about": SECRET,
                "phrases": [SECRET],
                "ask": SECRET,
            }
        ],
        "audited_scenes": [{"domain": "scene", "platform": "homeassistant", "unique_id": SECRET}],
        "soft_confirm": {"when_no_wake_word": True},
        "challenge_ttl_s": 30,
        "limits": {"key_alone_max_entities": 8, "witness_max_entities": 16},
        "weather": {
            "entity": {"domain": "weather", "platform": "met", "unique_id": SECRET},
            "timezone": "Europe/London",
        },
        "location": {"decimals": 3, "place": SECRET},
        "colors": {"key_alone": True},
        "agent_scenes": {"max_scenes": 12},
        "spoken": {"language": "en-GB", "timezone": "Europe/London"},
    }


def broken(where: tuple[str | int, ...], value: object) -> dict[str, Any]:
    """The valid file with one place replaced, removed (`REMOVED`) or appended to."""
    file = valid_file()
    holder: Any = file
    for step in where[:-1]:
        holder = holder[step]
    last = where[-1]
    if value is REMOVED:
        del holder[last]
    elif isinstance(last, int) and last == len(holder):
        holder.append(value)
    else:
        holder[last] = value
    return file


def assert_quotes_nothing(error: BaseException) -> None:
    """Neither marker is in the message, and nothing that quotes the file is chained to it."""
    assert error.__cause__ is None
    assert error.__context__ is None
    shown = str(error) + "".join(traceback.format_exception(error))
    assert SECRET not in shown
    assert SECRET_KEY not in shown


def refusal_of(file: object) -> PolicyDocumentError:
    """Parse `file`, which must be refused, and return the refusal after the no-echo check."""
    with pytest.raises(PolicyDocumentError) as refusal:
        parse_policy(file)  # type: ignore[arg-type]  # a YAML loader can hand over anything
    error = refusal.value
    assert isinstance(error, HasoError)
    assert str(error) == f"{error.path}: {error.problem}"
    assert_quotes_nothing(error)
    return error

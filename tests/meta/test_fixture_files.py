"""The two frozen files under tests/fixtures are Elm Cottage, as the REAL parsers read them.

Tests of the command line and of the key source copy these files as they are, and the doubles
`elm_clients()` and `elm_policy()` stand in for them everywhere else, so the two must not drift:
a key added to one and not to the other goes red here, whichever side was forgotten.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from haso_house.keys import parse_clients
from haso_house.policy import parse_policy
from haso_house.testing import elm_clients, elm_policy

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.mark.parametrize(
    ("name", "parse", "double"),
    [
        ("elm_clients.yaml", parse_clients, elm_clients),
        ("elm_policy.yaml", parse_policy, elm_policy),
    ],
)
def test_a_frozen_fixture_parses_into_the_elm_cottage_double_that_stands_in_for_it(
    name: str, parse: Callable[[Mapping[str, Any]], object], double: Callable[[], object]
) -> None:
    written = yaml.safe_load((FIXTURES / name).read_text(encoding="utf-8"))

    assert parse(written) == double()

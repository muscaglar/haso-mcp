"""`GateSettings` refuses values that would switch one of the gate's rules off without a sound.

A back-off of no length, or one that never starts, backs nobody off, and nothing in a log would
say so. The composition root builds the settings at start-up, so a bad value stops the server
there instead of serving without the rule.
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_mcp.gate import GateSettings
from tests.http_gate.harness import SETTINGS


@pytest.mark.parametrize(
    "values",
    [
        {"backoff_after": 0},
        {"backoff_after": -1},
        {"backoff_base_s": 0.0},
        {"backoff_base_s": -1.0},
        {"backoff_max_s": 0.0},
        {"backoff_max_s": -1.0},
        {"backoff_base_s": 2.0, "backoff_max_s": 1.0},
        {"backoff_base_s": math.nan},
        {"backoff_max_s": math.nan},
        {"backoff_max_s": math.inf},
        {"max_body_bytes": -1},
    ],
    ids=lambda values: ",".join(f"{name}={value}" for name, value in values.items()),
)
def test_a_value_that_would_switch_a_rule_off_is_refused(values: dict[str, float]) -> None:
    with pytest.raises(InvalidValueError):
        replace(SETTINGS, **values)


def test_the_smallest_values_that_still_enforce_every_rule_are_accepted() -> None:
    settings = GateSettings(
        allowed_hosts=(),
        max_body_bytes=0,
        backoff_after=1,
        backoff_base_s=0.5,
        backoff_max_s=0.5,
    )

    assert (settings.backoff_after, settings.backoff_base_s) == (1, 0.5)


def test_the_defaults_are_the_documented_ones() -> None:
    defaults = GateSettings(allowed_hosts=("127.0.0.1:*",))

    assert defaults.max_body_bytes == 65536
    assert (defaults.backoff_after, defaults.backoff_base_s, defaults.backoff_max_s) == (5, 1, 300)

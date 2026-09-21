"""Shared pytest configuration. Packages add fixtures in their own test directory.

Tests marked `live` (they need a socket or a real service) or `hardware` are skipped unless asked
for explicitly, so the default run is hermetic and socket-free. Tests marked
`requires_extra("module.name")` skip themselves when that MODULE of an optional dependency cannot
be imported.
"""

from __future__ import annotations

import importlib.util

import pytest

_OPT_IN = {"live": "--run-live", "hardware": "--run-hardware"}


def pytest_addoption(parser: pytest.Parser) -> None:
    for marker, flag in _OPT_IN.items():
        parser.addoption(
            flag, action="store_true", default=False, help=f"run tests marked {marker}"
        )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        for marker, flag in _OPT_IN.items():
            if item.get_closest_marker(marker) and not config.getoption(flag):
                item.add_marker(pytest.mark.skip(reason=f"needs {flag}"))
        extra = item.get_closest_marker("requires_extra")
        if extra is not None and not _importable(str(extra.args[0])):
            item.add_marker(pytest.mark.skip(reason=f"needs the optional extra {extra.args[0]!r}"))


def _importable(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:  # a parent package of a dotted name is missing
        return False

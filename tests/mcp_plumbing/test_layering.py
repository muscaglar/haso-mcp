"""The plumbing sees the domain, the ports and the SDK, and nothing else of this project.

import-linter enforces the same from pyproject.toml; this copy runs with the package's own tests
and names the five modules it is about.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.meta.source_scan import SRC, imported_modules

PLUMBING = ("envelope", "schemas", "arguments", "auth", "confirmation")
_LOWER_LAYER = {"confirmation": {"haso_mcp.envelope"}}
_VENDOR = ("mcp",)


def _imports_of(module: str) -> set[str]:
    path: Path = SRC / "haso_mcp" / f"{module}.py"
    return set(imported_modules(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("module", PLUMBING)
def test_a_plumbing_module_imports_only_the_domain_the_ports_and_the_sdk(module: str) -> None:
    def allowed(name: str) -> bool:
        root = name.partition(".")[0]
        return (
            name.startswith(("haso_house.domain", "haso_house.ports"))
            or name in _LOWER_LAYER.get(module, set())
            or root in _VENDOR
            or root in sys.stdlib_module_names
        )

    assert not sorted(name for name in _imports_of(module) if not allowed(name))


@pytest.mark.parametrize("module", ["envelope", "schemas", "arguments"])
def test_the_lowest_adapter_layer_has_no_sibling_imports(module: str) -> None:
    assert not {name for name in _imports_of(module) if name.startswith("haso_mcp")}


def test_only_the_modules_that_speak_the_protocol_import_the_sdk() -> None:
    speaks_mcp = {
        module for module in PLUMBING if any(n.startswith("mcp") for n in _imports_of(module))
    }

    assert speaks_mcp == {"envelope", "auth", "confirmation"}

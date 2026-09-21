"""What the modules of `haso_house.usecases` may import, name and construct, read off their source.

The import rules are the package's, so they are checked here once: what each module may import,
and that nothing outside reaches past `haso_house.usecases.__all__`. The rest is about the two
modules of the actuation path.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import haso_house.usecases
from tests.meta.source_scan import (
    called_attributes,
    called_names,
    imported_modules,
    is_inside,
    module_name,
    referenced_names,
    source_files,
)

_PACKAGE = Path(haso_house.usecases.__file__).parent
_MODULES = sorted(path.stem for path in _PACKAGE.glob("*.py") if path.stem != "__init__")
_ACTUATION = ("actuation", "control")
_ALLOWED = ("haso_house.domain", "haso_house.ports")
# The only use cases another use case builds on: the path its tools ride, what may leave, and
# the ONE door rule, which `policy_explain` reports and must not keep a copy of.
_BUILT_ON = {
    "control": {"haso_house.usecases.actuation"},
    "operator": {"haso_house.usecases.admission", "haso_house.usecases.redaction"},
}
_FORBIDDEN_NAMES = {"CallService", "ApprovalMinter", "ApprovalSeal", "claim_minter", "_MINT_PERMIT"}
_PROOFS = {"Evidence", "SoftConfirmation"}


def _source(name: str) -> str:
    return (_PACKAGE / f"{name}.py").read_text(encoding="utf-8")


def test_the_scan_covers_the_whole_package() -> None:
    assert {*_ACTUATION, "admission", "announcements", "operator", "reads", "redaction"} == {
        *_MODULES
    }


def test_the_rest_of_the_code_imports_use_cases_from_the_package_never_from_a_module() -> None:
    for path in source_files():
        if is_inside(path, "haso_house.usecases"):
            continue
        modules = imported_modules(path.read_text(encoding="utf-8"))
        inner = sorted(m for m in modules if m.startswith("haso_house.usecases."))
        assert not inner, f"{module_name(path)} reaches past the package surface into {inner}"


@pytest.mark.parametrize("name", _MODULES)
def test_a_use_case_module_imports_only_the_domain_and_the_ports(name: str) -> None:
    modules = {
        m for m in imported_modules(_source(name)) if m.split(".")[0] not in sys.stdlib_module_names
    }

    strangers = sorted(m for m in modules - _BUILT_ON.get(name, set()) if m not in _ALLOWED)

    assert not strangers, f"{name} may not import {strangers}"


@pytest.mark.parametrize("name", _ACTUATION)
def test_it_never_calls_a_service_names_the_actuating_request_or_reaches_a_minter(
    name: str,
) -> None:
    source = _source(name)

    assert "call_service" not in set(called_attributes(source))
    assert "mint" not in set(called_attributes(source))
    assert not _FORBIDDEN_NAMES & set(referenced_names(source))


@pytest.mark.parametrize("name", _ACTUATION)
def test_it_never_constructs_a_proof_of_its_own(name: str) -> None:
    # The ledger is the only source of a proof. A use case that built one would turn "the server
    # observed it" into "this code said so".
    assert not _PROOFS & set(called_names(_source(name)))


@pytest.mark.parametrize("name", _ACTUATION)
def test_speaker_identity_appears_nowhere(name: str) -> None:
    assert "speaker" not in _source(name).lower()
    assert "identity" not in _source(name).lower()

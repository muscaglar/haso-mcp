"""What the three modules of this package may import, name and construct, read off their source."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

from haso_house.usecases import actuation, control, fast_path
from tests.meta.source_scan import (
    called_attributes,
    called_names,
    imported_modules,
    referenced_names,
)


def _path(module: ModuleType) -> Path:
    assert module.__file__ is not None
    return Path(module.__file__)


_SOURCES = {module.__name__: _path(module) for module in (actuation, control, fast_path)}
_ALLOWED = ("haso_house.domain", "haso_house.ports", "haso_house.clock", "haso_house.usecases")
_STANDARD_LIBRARY = {"__future__", "collections.abc", "dataclasses"}
_FORBIDDEN_NAMES = {"CallService", "ApprovalMinter", "ApprovalSeal", "claim_minter", "_MINT_PERMIT"}
_PROOFS = {"Evidence", "SoftConfirmation"}


def _source(name: str) -> str:
    return _SOURCES[name].read_text(encoding="utf-8")


@pytest.mark.parametrize("name", sorted(_SOURCES))
def test_it_imports_only_the_domain_the_ports_and_the_clock(name: str) -> None:
    modules = set(imported_modules(_source(name))) - _STANDARD_LIBRARY

    strangers = sorted(m for m in modules if not m.startswith(_ALLOWED))

    assert not strangers, f"{name} may not import {strangers}"
    own = {m for m in modules if m.startswith("haso_house.usecases")}
    assert own <= {"haso_house.usecases.actuation"}


@pytest.mark.parametrize("name", sorted(_SOURCES))
def test_it_never_calls_a_service_names_the_actuating_request_or_reaches_a_minter(
    name: str,
) -> None:
    source = _source(name)

    assert "call_service" not in set(called_attributes(source))
    assert "mint" not in set(called_attributes(source))
    assert not _FORBIDDEN_NAMES & set(referenced_names(source))


@pytest.mark.parametrize("name", sorted(_SOURCES))
def test_it_never_constructs_a_proof_of_its_own(name: str) -> None:
    # The ledger is the only source of a proof. A use case that built one would turn "the server
    # observed it" into "this code said so".
    assert not _PROOFS & set(called_names(_source(name)))


@pytest.mark.parametrize("name", sorted(_SOURCES))
def test_speaker_identity_appears_nowhere(name: str) -> None:
    assert "speaker" not in _source(name).lower()
    assert "identity" not in _source(name).lower()

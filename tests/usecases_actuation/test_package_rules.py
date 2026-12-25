"""What the modules of `haso_house.usecases` may import and construct, read off their source.

Two rules that nothing else holds. import-linter keeps the concrete core modules and four vendor
libraries out, but not any other library and not a sibling use case; and
`tests/meta/test_architecture_rules.py` watches who builds `Evidence`, not who builds a
`SoftConfirmation`. (Both belong with the other source scans in `tests/meta`.)
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import haso_house.usecases
from tests.meta.source_scan import called_names, imported_modules

_PACKAGE = Path(haso_house.usecases.__file__).parent
_MODULES = sorted(path.stem for path in _PACKAGE.glob("*.py") if path.stem != "__init__")
_ACTUATION = ("actuation", "agent_scenes", "control", "scene_saving", "undo")
_ALLOWED = ("haso_house.domain", "haso_house.ports")
# The only use cases another use case builds on: the path its tools ride, what the trail keeps of
# a call on it, the agent scenes a sentence may name, what may leave (an operator's rows, the rows of
# a read, the names of a node's vocabulary), how a sentence that names a routine or a scene whole is
# reported, and the volumes an `unmute` of a player that cannot mute sets back.
_BUILT_ON = {
    "actuation": {
        "haso_house.usecases.answers",
        "haso_house.usecases.call_records",
        "haso_house.usecases.muting",
        "haso_house.usecases.undo",
    },
    "agent_scenes": {
        "haso_house.usecases.actuation",
        "haso_house.usecases.answers",
        "haso_house.usecases.named_plans",
    },
    "control": {
        "haso_house.usecases.actuation",
        "haso_house.usecases.agent_scenes",
        "haso_house.usecases.answers",
        "haso_house.usecases.named_plans",
        "haso_house.usecases.undo",
    },
    "operator": {
        "haso_house.usecases.agent_scenes",
        "haso_house.usecases.muting",
        "haso_house.usecases.redaction",
    },
    "reads": {"haso_house.usecases.read_rows", "haso_house.usecases.vocabulary"},
    "scene_saving": {
        "haso_house.usecases.actuation",
        "haso_house.usecases.agent_scenes",
        "haso_house.usecases.vocabulary",
    },
    "undo": {"haso_house.usecases.muting"},
    "vocabulary": {"haso_house.usecases.agent_scenes"},
}
_PROOFS = {"Evidence", "SoftConfirmation"}


def _source(name: str) -> str:
    return (_PACKAGE / f"{name}.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", _MODULES)
def test_a_use_case_module_imports_only_the_domain_and_the_ports(name: str) -> None:
    modules = {
        m for m in imported_modules(_source(name)) if m.split(".")[0] not in sys.stdlib_module_names
    }

    strangers = sorted(m for m in modules - _BUILT_ON.get(name, set()) if m not in _ALLOWED)

    assert not strangers, f"{name} may not import {strangers}"


@pytest.mark.parametrize("name", _ACTUATION)
def test_it_never_constructs_a_proof_of_its_own(name: str) -> None:
    # The ledger is the only source of a proof. A use case that built one would turn "the server
    # observed it" into "this code said so".
    assert not _PROOFS & set(called_names(_source(name)))

"""Each facade fits its role ports, and only VoiceHa has any way of changing the house.

The assignments below are checked by pyright, which is what "implements the port" means for a
structural protocol. The rest is checked at run time: the public surface of each class, and the
names the two read-only modules mention.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import ModuleType

import pytest

from haso_house.ha import operator_ha, voice_ha, witness_ha
from haso_house.ha.operator_ha import OperatorHa
from haso_house.ha.voice_ha import VoiceHa
from haso_house.ha.witness_ha import WitnessHa
from haso_house.ports.ha_roles import (
    DiagnosticsReader,
    RecorderReader,
    SentenceRecogniser,
    ServiceCaller,
    WitnessFeed,
)
from tests.ha_facades.voice_rig import voice_rig

_ACTUATING_NAMES = frozenset({"CallService", "ServiceCall", "HouseService", "call_service"})


def _public_members(facade: type[object]) -> set[str]:
    return {name for name, _ in inspect.getmembers(facade) if not name.startswith("_")}


def _names_mentioned(module: ModuleType) -> set[str]:
    path = inspect.getsourcefile(module)
    assert path is not None
    names: set[str] = set()
    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(node.name)
    return names


def test_each_facade_is_assignable_to_its_role_ports() -> None:
    rig = voice_rig()
    caller: ServiceCaller = rig.voice
    recogniser: SentenceRecogniser = rig.voice
    recorder: RecorderReader = rig.voice
    diagnostics: DiagnosticsReader = OperatorHa(rig.link)
    feed: WitnessFeed = WitnessHa(rig.link)

    assert all((caller, recogniser, recorder, diagnostics, feed))


def test_each_facade_offers_its_role_and_not_one_method_more() -> None:
    assert _public_members(VoiceHa) == {"call_service", "recognise", "history", "statistics"}
    assert _public_members(OperatorHa) == {"history", "logbook", "system_log"}
    assert _public_members(WitnessHa) == {"watch", "current_state"}


@pytest.mark.parametrize("module", [operator_ha, witness_ha], ids=["operator_ha", "witness_ha"])
def test_the_read_only_facades_never_name_anything_that_actuates(module: ModuleType) -> None:
    assert not _names_mentioned(module) & _ACTUATING_NAMES


def test_the_scan_would_notice_the_voice_facade() -> None:
    # The same scan over the one module that MAY actuate, so that a scan which stops seeing
    # anything is itself caught.
    assert _names_mentioned(voice_ha) >= _ACTUATING_NAMES


@pytest.mark.parametrize(
    "module", [voice_ha, operator_ha, witness_ha], ids=["voice_ha", "operator_ha", "witness_ha"]
)
def test_no_facade_module_keeps_anything_at_module_level_that_can_be_rewritten(
    module: ModuleType,
) -> None:
    # The rule ids a refusal is reported under live in a module constant. An importer that
    # could rewrite it could relabel every later alert of the process.
    rewritable = [
        name
        for name, value in vars(module).items()
        if not name.startswith("__") and isinstance(value, dict | list | set | bytearray)
    ]
    assert rewritable == []

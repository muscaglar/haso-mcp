"""What the operator services ARE: which ports they fit, what they import, what they cannot hold.

"Unable to act" is a property of the object graph, so it is tested on the source and on the
constructors, not by watching a call go wrong.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import get_type_hints

from haso_house.ports.actuation_path import (
    ActionRunner,
    HouseView,
    PolicyDecider,
    PolicyExplainer,
    TargetLookup,
    UtterancePlanner,
)
from haso_house.ports.admission import CallGuard
from haso_house.ports.application import ExplainUseCase, OperatorUseCase
from haso_house.ports.challenges import ChallengeLedger
from haso_house.ports.client_state import ClientDirectory, RateLimiter
from haso_house.ports.clock import Clock
from haso_house.ports.ha_roles import DiagnosticsReader, ServiceCaller
from haso_house.ports.ids import IdSource
from haso_house.ports.stores import AuditSink
from haso_house.ports.telemetry import Telemetry
from haso_house.usecases import operator, redaction
from haso_house.usecases.operator import ExplainService, OperatorService
from tests.usecases_operator.rig import bench

MODULES = (operator, redaction)
ALLOWED_IMPORTS = ("haso_house.domain.", "haso_house.ports.")
ALLOWED_MODULES = {"haso_house.clock", "haso_house.usecases.redaction"}
STANDARD_LIBRARY = {"__future__", "collections.abc", "dataclasses", "datetime", "enum", "re"}


def _tree(module: object) -> ast.Module:
    assert inspect.ismodule(module)
    return ast.parse(Path(inspect.getsourcefile(module) or "").read_text(encoding="utf-8"))


def _imports(module: object) -> set[str]:
    nodes = ast.walk(_tree(module))
    found = {node.module or "" for node in nodes if isinstance(node, ast.ImportFrom)}
    plain = (node for node in ast.walk(_tree(module)) if isinstance(node, ast.Import))
    return found | {alias.name for node in plain for alias in node.names}


def _names(module: object) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(_tree(module)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
    return names


def test_each_service_fits_its_driving_port() -> None:
    rig = bench()

    diagnostics: OperatorUseCase = rig.operator
    explanations: ExplainUseCase = rig.explainer

    assert isinstance(diagnostics, OperatorService)
    assert isinstance(explanations, ExplainService)


def test_the_package_imports_only_the_domain_the_ports_and_the_clock() -> None:
    for module in MODULES:
        foreign = {
            name
            for name in _imports(module)
            if not name.startswith(ALLOWED_IMPORTS)
            and name not in ALLOWED_MODULES | STANDARD_LIBRARY
        }
        assert not foreign, f"{module.__name__} imports {sorted(foreign)}"


def test_the_explain_service_is_built_only_from_things_that_read_or_describe() -> None:
    collaborators = get_type_hints(ExplainService.__init__)
    del collaborators["return"]

    assert collaborators == {
        "guard": CallGuard,
        "house": HouseView,
        "clients": ClientDirectory,
        "lookup": TargetLookup,
        "planner": UtterancePlanner,
        "explainer": PolicyExplainer,
        "ids": IdSource,
        "telemetry": Telemetry,
        "clock": Clock,
    }
    for able_to_act in (ActionRunner, ChallengeLedger, ServiceCaller, PolicyDecider, RateLimiter):
        assert able_to_act not in collaborators.values()


def test_no_service_falls_back_to_a_clock_of_its_own() -> None:
    for service in (OperatorService, ExplainService):
        clock = inspect.signature(service.__init__).parameters["clock"]

        # A forgotten clock must fail at construction, not run a virtual-time test on real time.
        assert clock.default is inspect.Parameter.empty, service.__name__
    assert "SystemClock" not in _names(operator) | _names(redaction)


def test_the_operator_service_is_built_only_from_things_that_read() -> None:
    collaborators = get_type_hints(OperatorService.__init__)
    del collaborators["return"]

    assert collaborators == {
        "guard": CallGuard,
        "house": HouseView,
        "clients": ClientDirectory,
        "diagnostics": DiagnosticsReader,
        "audit": AuditSink,
        "clock": Clock,
        "telemetry": Telemetry,
    }


def test_nothing_that_could_act_or_approve_is_even_named_in_the_package() -> None:
    forbidden = {
        "ActionRunner", "ChallengeLedger", "ServiceCaller", "PolicyDecider", "ApprovedAction",
        "ApprovalMinter", "ApprovalSeal", "ActuationRef", "ServiceCall", "RateLimiter",
        "TaintLedger", "OutboxStore", "AnnouncementQueue",
    }  # fmt: skip

    for module in MODULES:
        assert not forbidden & _names(module), module.__name__


def test_the_package_has_no_use_for_an_idempotency_key() -> None:
    for module in MODULES:
        source = Path(inspect.getsourcefile(module) or "").read_text(encoding="utf-8")
        assert "idempotency" not in source.lower(), module.__name__


def test_nothing_in_the_package_calls_a_method_that_writes_or_actuates() -> None:
    writing = {"record", "call_service", "execute", "evaluate", "issue", "consume", "put",
               "discard", "enqueue", "taint_sessions_of", "try_mint"}  # fmt: skip

    for module in MODULES:
        called = {
            node.func.attr
            for node in ast.walk(_tree(module))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not writing & called, module.__name__

"""What the operator services ARE: which ports they fit and what they cannot hold.

"Unable to act" is a property of the object graph, so it is tested on the source and on the
constructors, not by watching a call go wrong.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import get_type_hints

from haso_house.ports import (
    ActionRunner,
    AuditSink,
    CallGuard,
    ChallengeLedger,
    ClientDirectory,
    Clock,
    DiagnosticsReader,
    ExplainUseCase,
    HouseView,
    IdSource,
    OperatorUseCase,
    PolicyDecider,
    PolicyExplainer,
    RateLimiter,
    ServiceCaller,
    TargetLookup,
    Telemetry,
    UtterancePlanner,
)
from haso_house.usecases import ExplainService, OperatorService, operator, redaction
from tests.meta.source_scan import called_attributes, referenced_names
from tests.usecases_operator.rig import bench

SOURCES = {
    module.__name__: Path(inspect.getsourcefile(module) or "").read_text(encoding="utf-8")
    for module in (operator, redaction)
}


def test_each_service_fits_its_driving_port() -> None:
    rig = bench()

    diagnostics: OperatorUseCase = rig.operator
    explanations: ExplainUseCase = rig.explainer

    assert isinstance(diagnostics, OperatorService)
    assert isinstance(explanations, ExplainService)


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
    for name, source in SOURCES.items():
        assert "SystemClock" not in set(referenced_names(source)), name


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

    for name, source in SOURCES.items():
        assert not forbidden & set(referenced_names(source)), name


def test_the_package_has_no_use_for_an_idempotency_key() -> None:
    for name, source in SOURCES.items():
        assert "idempotency" not in source.lower(), name


def test_nothing_in_the_package_calls_a_method_that_writes_or_actuates() -> None:
    writing = {"record", "call_service", "execute", "evaluate", "issue", "consume", "put",
               "discard", "enqueue", "taint_sessions_of", "try_mint"}  # fmt: skip

    for name, source in SOURCES.items():
        assert not writing & set(called_attributes(source)), name

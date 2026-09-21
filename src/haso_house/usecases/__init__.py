"""Application services: one method per tool, composing the core in a fixed order.

Each service is admitted by the call guard (`admission`: client kind, scope, suspension, rate
limit), takes one snapshot, resolves, asks the policy engine, runs or refuses, audits and measures,
and always answers with a `ToolEnvelope`. They implement the driving ports in
`haso_house.ports`, depend only on ports (never on a concrete core module) and know nothing about
MCP or HTTP. `control` (on the path in `actuation`), `reads` and `announcements` serve voice nodes
and automations; `operator` (through `redaction`) serves read-only diagnostics.

The names below are what the composition root builds. Everything else is internal.
"""

from haso_house.usecases.actuation import ActuationDeps
from haso_house.usecases.admission import Admission
from haso_house.usecases.announcements import AnnouncementService, HelloService, NodeService
from haso_house.usecases.control import ControlService, FastPathService
from haso_house.usecases.operator import ExplainService, OperatorService
from haso_house.usecases.reads import ReadService

__all__ = [
    "ActuationDeps",
    "Admission",
    "AnnouncementService",
    "ControlService",
    "ExplainService",
    "FastPathService",
    "HelloService",
    "NodeService",
    "OperatorService",
    "ReadService",
]

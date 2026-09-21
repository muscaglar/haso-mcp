"""The production implementation of the `Telemetry` port: structlog, OpenTelemetry, Prometheus.

The only package that imports a telemetry library. Only the composition root imports it, and
must call `configure_logging` before it builds anything else.
"""

from haso_house.telemetry.facade import ExportFailures, TelemetryFacade
from haso_house.telemetry.logging import configure_logging
from haso_house.telemetry.metrics import PrometheusMetrics
from haso_house.telemetry.tracing import OtlpExtraMissingError, build_tracer

__all__ = [
    "ExportFailures",
    "OtlpExtraMissingError",
    "PrometheusMetrics",
    "TelemetryFacade",
    "build_tracer",
    "configure_logging",
]

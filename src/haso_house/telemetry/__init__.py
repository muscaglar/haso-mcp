"""The production implementation of the `Telemetry` port: structlog, OpenTelemetry, Prometheus.

It fails open and is time-bounded (see `facade`). This is the only package that imports a
telemetry library, and only the composition root imports this package. The recording double used
by tests lives in `haso_house.testing`.

The composition root wires it logging first (see `configure_logging`): the logger, then
`PrometheusMetrics()` (its `render` is the `/metrics` page), then
`build_tracer(..., on_export_failure=ExportFailures(logger, metrics).span_export_failed)`, and
last `TelemetryFacade(logger, tracer, metrics)`.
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

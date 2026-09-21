"""The production implementation of the `Telemetry` port: structlog, OpenTelemetry, Prometheus.

`logging` configures structlog (JSON lines in production, key-value in development) with the
redaction processor; `tracing` and `metrics` build the OpenTelemetry tracer and the Prometheus
registry from the catalogue in `haso_house.ports`; `facade` joins the three behind the port, fails
open and is time-bounded. This is the only package that imports a telemetry library, and only the
composition root imports this package. The recording double used by tests lives in
`haso_house.testing`.
"""

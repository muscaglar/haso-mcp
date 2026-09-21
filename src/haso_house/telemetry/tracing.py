"""The OpenTelemetry tracer, with optional OTLP export that can never hold up the work it traces.

Without an endpoint the tracer still makes real spans (they nest, and they carry the bound
context), they are simply not sent anywhere. With an endpoint, finished spans go to a bounded
in-memory queue and are sent by OpenTelemetry's batch processor on its own thread, each export
bounded in time, so no call of the `Telemetry` port ever waits on the network. A collector that
is down costs spans, never a request: the exporter is wrapped so that a failure is reported and
swallowed.

The OTLP exporter is the optional `otlp` extra. It is imported only when an endpoint is set.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import cast

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

from haso_house.domain.errors import HasoError

type ExportFailureHook = Callable[[str, bool], None]
"""Told the class name of whatever made an export fail, and whether the step before it failed too.

Called on the exporting thread. The second argument lets the listener log the start of an outage
once while it still counts every failed batch.
"""

TRACER_NAME = "haso_house"
EXPORT_REJECTED = "ExportRejected"
"""The `error_type` reported when an exporter answers FAILURE without raising anything."""

_OTLP_MODULE = "opentelemetry.exporter.otlp.proto.http.trace_exporter"
_OTLP_TRACES_PATH = "/v1/traces"
_EXPORT_TIMEOUT_S = 5
_QUEUE_SIZE = 2048
_BATCH_SIZE = 512
_SCHEDULE_DELAY_MS = 5000


class OtlpExtraMissingError(HasoError):
    """`otlp_endpoint` is set, but the OTLP exporter of the `otlp` extra is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "otlp_endpoint is set, but the OTLP trace exporter is not installed. "
            "Install the optional extra: pip install 'haso-mcp[otlp]' (or unset otlp_endpoint)."
        )


class FailOpenSpanExporter(SpanExporter):
    """Wraps a span exporter so that a failed export is reported, and never raised.

    Telemetry must not break the work it observes, and it must not fail silently either: the
    hook is how a dead collector becomes `telemetry.export.failed` and a counter. Every step is
    guarded, shutting down included: that one runs while the interpreter exits, where an
    escaping error would be printed with its message, past the log pipeline.
    """

    def __init__(self, inner: SpanExporter, on_failure: ExportFailureHook) -> None:
        self._inner = inner
        self._on_failure = on_failure
        self._failing = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export a batch; on any failure report its kind and answer FAILURE."""
        try:
            result = self._inner.export(spans)
        except Exception as error:
            self._report(type(error).__name__)
            return SpanExportResult.FAILURE
        if result is SpanExportResult.SUCCESS:
            self._failing = False
        else:
            self._report(EXPORT_REJECTED)
        return result

    def shutdown(self) -> None:
        """Shut the wrapped exporter down; a failure to do so is reported, not raised."""
        try:
            self._inner.shutdown()
        except Exception as error:
            self._report(type(error).__name__)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Ask the wrapped exporter to send what it holds; False when it could not."""
        try:
            return self._inner.force_flush(timeout_millis)
        except Exception as error:
            self._report(type(error).__name__)
            return False

    def _report(self, error_type: str) -> None:
        repeated, self._failing = self._failing, True
        # The hook logs and counts. If that fails too there is nobody left to tell.
        with suppress(Exception):
            self._on_failure(error_type, repeated)


def load_otlp_exporter(endpoint: str) -> SpanExporter:
    """Build the OTLP/HTTP span exporter for `endpoint`, importing it only now.

    `endpoint` is the collector's base URL or its full traces URL; every export is bounded to
    five seconds.

    Raises:
        OtlpExtraMissingError: The `otlp` extra is not installed.
    """
    try:
        module = importlib.import_module(_OTLP_MODULE)
    except ImportError as error:
        raise OtlpExtraMissingError from error
    exporter_class = cast("Callable[..., SpanExporter]", module.OTLPSpanExporter)
    return exporter_class(endpoint=_traces_url(endpoint), timeout=_EXPORT_TIMEOUT_S)


def build_tracer(
    *,
    service_name: str,
    otlp_endpoint: str | None,
    on_export_failure: ExportFailureHook | None = None,
) -> trace.Tracer:
    """Build the tracer the facade opens spans with.

    The provider behind it is also registered as the process's OpenTelemetry provider when none
    is registered yet, which is what lets the MCP SDK's own `tools/call <tool>` server span
    join our traces (docs/TELEMETRY.md section 4). The first tracer built in a process wins;
    that is OpenTelemetry's own rule.

    Args:
        service_name: The `service.name` every span is attributed to.
        otlp_endpoint: Where to send spans, or None to keep them in the process.
        on_export_failure: Told of each export failure, on the exporting thread. The
            composition root passes `ExportFailures.span_export_failed`.

    Raises:
        OtlpExtraMissingError: An endpoint is set and the `otlp` extra is not installed.
    """
    provider = TracerProvider(resource=Resource({"service.name": service_name}))
    if otlp_endpoint is not None:
        exporter = FailOpenSpanExporter(
            load_otlp_exporter(otlp_endpoint), on_export_failure or _ignore_failure
        )
        # The SDK stores `export_timeout_millis` and never reads it (1.44): what bounds an
        # export is the exporter's own timeout, set in `load_otlp_exporter`.
        provider.add_span_processor(
            BatchSpanProcessor(
                exporter,
                max_queue_size=_QUEUE_SIZE,
                schedule_delay_millis=_SCHEDULE_DELAY_MS,
                max_export_batch_size=_BATCH_SIZE,
                export_timeout_millis=_EXPORT_TIMEOUT_S * 1000,
            )
        )
    if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
        trace.set_tracer_provider(provider)
    return provider.get_tracer(TRACER_NAME)


def _traces_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    return base if base.endswith(_OTLP_TRACES_PATH) else base + _OTLP_TRACES_PATH


def _ignore_failure(error_type: str, repeated: bool) -> None:
    """Stand in for the hook when nobody wants to hear about export failures."""

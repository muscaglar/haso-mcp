"""The OpenTelemetry tracer, with optional OTLP export that can never hold up the work it traces.

Without an endpoint spans are real (they nest and carry the bound context) and go nowhere. With
one, OpenTelemetry's batch processor sends them from its bounded queue on its own thread, each
export bounded in time, so no call of the `Telemetry` port waits on the network; the exporter is
wrapped so that a collector that is down costs spans, never a request. The OTLP exporter is the
optional `otlp` extra and is imported only when an endpoint is set.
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

from haso_house.domain import HasoError

type ExportFailureHook = Callable[[str, bool], None]
"""Told, on the exporting thread, the class name of what made an export fail and whether the
export before it failed too: a listener can log an outage once and still count every batch."""

EXPORT_REJECTED = "ExportRejected"
"""The `error_type` reported when an exporter answers FAILURE without raising anything."""

_TRACER_NAME = "haso_house"
_OTLP_MODULE = "opentelemetry.exporter.otlp.proto.http.trace_exporter"
_OTLP_TRACES_PATH = "/v1/traces"
# The only time bound on an export: the SDK's batch processor has none of its own that it reads.
_EXPORT_TIMEOUT_S = 5


class OtlpExtraMissingError(HasoError):
    """`otlp_endpoint` is set, but the OTLP exporter of the `otlp` extra is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "otlp_endpoint is set, but the OTLP trace exporter is not installed. "
            "Install the optional extra: pip install 'haso-mcp[otlp]' (or unset otlp_endpoint)."
        )


class FailOpenSpanExporter(SpanExporter):
    """Wraps a span exporter so that a failure is reported to the hook, and never raised.

    Shutting down is guarded too: it runs while the interpreter exits, where an escaping error
    would be printed with its message, past the log pipeline.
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
    """Build the OTLP/HTTP span exporter for the collector's base or traces URL, time-bounded.

    Raises:
        OtlpExtraMissingError: The `otlp` extra is not installed.
    """
    try:
        module = importlib.import_module(_OTLP_MODULE)
    except ImportError as error:
        raise OtlpExtraMissingError from error
    exporter_class = cast("Callable[..., SpanExporter]", module.OTLPSpanExporter)
    base = endpoint.rstrip("/")
    url = base if base.endswith(_OTLP_TRACES_PATH) else base + _OTLP_TRACES_PATH
    return exporter_class(endpoint=url, timeout=_EXPORT_TIMEOUT_S)


def build_tracer(
    *,
    service_name: str,
    otlp_endpoint: str | None,
    on_export_failure: ExportFailureHook | None = None,
) -> trace.Tracer:
    """Build the tracer the facade opens spans with.

    Its provider also becomes the process's OpenTelemetry provider when none is registered yet,
    which lets the MCP SDK's own `tools/call <tool>` span join our traces (docs/TELEMETRY.md
    section 4).

    Args:
        service_name: The `service.name` every span is attributed to.
        otlp_endpoint: Where to send spans, or None to keep them in the process.
        on_export_failure: Told of each export failure: `ExportFailures.span_export_failed`.

    Raises:
        OtlpExtraMissingError: An endpoint is set and the `otlp` extra is not installed.
    """
    provider = TracerProvider(resource=Resource({"service.name": service_name}))
    if otlp_endpoint is not None:
        exporter = FailOpenSpanExporter(
            load_otlp_exporter(otlp_endpoint), on_export_failure or _ignore_failure
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
    if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
        trace.set_tracer_provider(provider)
    return provider.get_tracer(_TRACER_NAME)


def _ignore_failure(error_type: str, repeated: bool) -> None:
    """Stand in for the hook when nobody wants to hear about export failures."""

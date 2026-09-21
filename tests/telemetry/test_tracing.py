"""The tracer: real spans without a collector, and a collector that can fail without harm."""

from __future__ import annotations

import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from types import ModuleType

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import Tracer as SdkTracer
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExportResult

from haso_house.telemetry.tracing import (
    EXPORT_REJECTED,
    FailOpenSpanExporter,
    OtlpExtraMissingError,
    build_tracer,
    load_otlp_exporter,
)
from tests.telemetry.wiring import HeardFailures, ScriptedExporter

OTLP_MODULE = "opentelemetry.exporter.otlp.proto.http.trace_exporter"
COLLECTOR = "http://collector.example:4318"


@pytest.fixture
def otlp_installed(monkeypatch: pytest.MonkeyPatch) -> list[ScriptedExporter]:
    """Pretend the `otlp` extra is installed; returns the exporters that get built."""
    built: list[ScriptedExporter] = []

    def otlp_span_exporter(*, endpoint: str, timeout: float) -> ScriptedExporter:
        built.append(ScriptedExporter(endpoint=endpoint, timeout=timeout))
        return built[-1]

    module = ModuleType(OTLP_MODULE)
    module.__dict__["OTLPSpanExporter"] = otlp_span_exporter
    monkeypatch.setitem(sys.modules, OTLP_MODULE, module)
    return built


@pytest.fixture
def otlp_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the import fail as it does without the extra, whether or not it is installed."""
    monkeypatch.setitem(sys.modules, OTLP_MODULE, None)


@contextmanager
def _exporting_tracer(failures: HeardFailures) -> Generator[SdkTracer]:
    tracer = build_tracer(
        service_name="haso-mcp", otlp_endpoint=COLLECTOR, on_export_failure=failures
    )
    assert isinstance(tracer, SdkTracer)
    try:
        yield tracer
    finally:
        tracer.span_processor.shutdown()


def test_without_an_endpoint_spans_are_real_nested_and_named_after_the_service(
    otlp_missing: None,
) -> None:
    tracer = build_tracer(service_name="haso-mcp", otlp_endpoint=None)

    with (
        tracer.start_as_current_span("http.request") as outer,
        tracer.start_as_current_span("tool.call") as inner,
    ):
        pass

    assert isinstance(tracer, SdkTracer)
    assert tracer.resource.attributes["service.name"] == "haso-mcp"
    assert outer.is_recording() is False, "ended"
    assert inner.get_span_context().is_valid
    assert inner.get_span_context().trace_id == outer.get_span_context().trace_id


def test_the_first_tracer_is_registered_for_libraries_that_trace_on_their_own(
    registered_providers: list[trace.TracerProvider],
) -> None:
    tracer = build_tracer(service_name="haso-mcp", otlp_endpoint=None)

    (provider,) = registered_providers
    assert isinstance(provider, TracerProvider)
    assert isinstance(tracer, SdkTracer)
    assert provider.resource is tracer.resource


def test_a_provider_that_is_already_registered_is_left_alone(
    registered_providers: list[trace.TracerProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    somebody_elses = TracerProvider(shutdown_on_exit=False)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: somebody_elses)

    build_tracer(service_name="haso-mcp", otlp_endpoint=None)

    assert registered_providers == []


def test_an_endpoint_without_the_otlp_extra_is_a_clear_error_naming_the_extra(
    otlp_missing: None,
) -> None:
    with pytest.raises(OtlpExtraMissingError, match=r"haso-mcp\[otlp\]"):
        load_otlp_exporter(COLLECTOR)
    with pytest.raises(OtlpExtraMissingError, match="optional extra"):
        build_tracer(service_name="haso-mcp", otlp_endpoint=COLLECTOR)


@pytest.mark.parametrize(
    "endpoint",
    [COLLECTOR, COLLECTOR + "/", COLLECTOR + "/v1/traces", COLLECTOR + "/v1/traces/"],
)
def test_the_exporter_gets_the_traces_url_and_a_time_limit(
    endpoint: str, otlp_installed: list[ScriptedExporter]
) -> None:
    load_otlp_exporter(endpoint)

    (exporter,) = otlp_installed
    assert exporter.endpoint == "http://collector.example:4318/v1/traces"
    assert 0 < exporter.timeout <= 10, "every export is bounded in time"


def test_finished_spans_are_sent_by_the_batch_thread_never_by_the_one_that_ended_them(
    otlp_installed: list[ScriptedExporter],
) -> None:
    failures = HeardFailures()

    with _exporting_tracer(failures) as tracer:
        tracer.start_span("house.sync").end()
    # Leaving the block shuts the processor down: its thread sends what is queued, then stops.

    (exporter,) = otlp_installed
    assert exporter.exported == ["house.sync"]
    assert exporter.export_threads, "nothing was exported"
    assert threading.get_ident() not in exporter.export_threads
    assert failures.heard == []
    assert exporter.shut_down


@pytest.mark.parametrize(
    ("answer", "reported"),
    [
        (ConnectionRefusedError("collector.example refused"), "ConnectionRefusedError"),
        (SpanExportResult.FAILURE, EXPORT_REJECTED),
    ],
)
def test_a_collector_that_is_down_is_reported_through_the_hook_and_nothing_is_raised(
    answer: SpanExportResult | Exception,
    reported: str,
    otlp_installed: list[ScriptedExporter],
) -> None:
    failures = HeardFailures()

    with _exporting_tracer(failures) as tracer:
        otlp_installed[0].answer = answer
        tracer.start_span("ha.request").end()
        tracer.span_processor.force_flush()

    assert failures.heard == [(reported, False)]


def test_the_wrapper_answers_failure_instead_of_raising() -> None:
    failures = HeardFailures()
    inner = ScriptedExporter()
    inner.answer = TimeoutError("collector.example timed out")

    result = FailOpenSpanExporter(inner, failures).export([])

    assert result is SpanExportResult.FAILURE
    assert failures.heard == [("TimeoutError", False)], "the class name, never the message"


def test_a_successful_export_reports_nothing() -> None:
    failures = HeardFailures()

    result = FailOpenSpanExporter(ScriptedExporter(), failures).export([])

    assert result is SpanExportResult.SUCCESS
    assert failures.heard == []


def test_a_collector_that_stays_down_is_a_new_failure_once_and_a_repeated_one_after_that() -> None:
    failures = HeardFailures()
    inner = ScriptedExporter()
    exporter = FailOpenSpanExporter(inner, failures)

    inner.answer = ConnectionRefusedError("collector.example refused")
    exporter.export([])
    exporter.export([])
    inner.answer = SpanExportResult.FAILURE
    exporter.export([])
    inner.answer = SpanExportResult.SUCCESS
    exporter.export([])
    inner.answer = SpanExportResult.FAILURE
    exporter.export([])

    assert failures.heard == [
        ("ConnectionRefusedError", False),
        ("ConnectionRefusedError", True),
        (EXPORT_REJECTED, True),
        (EXPORT_REJECTED, False),
    ], "every failure is told (and counted); only the first of an outage is a new one"


def test_a_hook_that_fails_cannot_break_the_export_either() -> None:
    def broken_hook(error_type: str, repeated: bool) -> None:
        raise RuntimeError(error_type)

    inner = ScriptedExporter()
    inner.answer = SpanExportResult.FAILURE

    assert FailOpenSpanExporter(inner, broken_hook).export([]) is SpanExportResult.FAILURE


def test_shutdown_and_flush_are_passed_on_to_the_real_exporter() -> None:
    inner = ScriptedExporter()
    wrapper = FailOpenSpanExporter(inner, HeardFailures())

    assert wrapper.force_flush(1500) is True
    wrapper.shutdown()

    assert inner.flushed_with == 1500
    assert inner.shut_down


def test_an_exporter_that_cannot_flush_or_shut_down_is_reported_and_nothing_is_raised() -> None:
    failures = HeardFailures()
    inner = ScriptedExporter()
    inner.closing_fails_with = OSError("the session to collector.example is already closed")
    wrapper = FailOpenSpanExporter(inner, failures)

    flushed = wrapper.force_flush()
    wrapper.shutdown()

    assert flushed is False
    assert failures.heard == [("OSError", False), ("OSError", True)]


def test_export_failures_are_swallowed_when_nobody_asked_to_hear_of_them(
    otlp_installed: list[ScriptedExporter],
) -> None:
    tracer = build_tracer(service_name="haso-mcp", otlp_endpoint=COLLECTOR)
    assert isinstance(tracer, SdkTracer)
    otlp_installed[0].answer = SpanExportResult.FAILURE

    tracer.start_span("ha.request").end()
    tracer.span_processor.force_flush()
    tracer.span_processor.shutdown()


@pytest.mark.requires_extra("opentelemetry.exporter")
def test_with_the_otlp_extra_the_real_exporter_is_built_with_its_time_limit() -> None:
    # `opentelemetry.exporter` is a namespace any exporter distribution provides (the mark can
    # only ask for that much), so ask for the one module the `otlp` extra brings as well.
    pytest.importorskip(OTLP_MODULE)

    exporter = load_otlp_exporter(COLLECTOR)
    tracer = build_tracer(service_name="haso-mcp", otlp_endpoint=COLLECTOR)

    # The SDK's batch processor ignores its own export timeout, so this is the only bound.
    assert getattr(exporter, "_timeout", None) == 5
    assert getattr(exporter, "_endpoint", None) == COLLECTOR + "/v1/traces"
    assert isinstance(tracer, SdkTracer)
    exporter.shutdown()
    tracer.span_processor.shutdown()

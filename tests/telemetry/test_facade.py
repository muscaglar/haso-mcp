"""The production facade does what the port promises, and still refuses what would harm people.

Context and spans first. Then the backstops: the facade does not police the catalogue (the
recording double does), but a secret, a sentence or audio must not get out through it either.
Remove a backstop and those tests go red.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.trace import StatusCode

from haso_house.domain import CallStatus, EnvelopeStatus, HouseService
from haso_house.ports import LogEvent, LogLevel, SpanName, Telemetry
from haso_house.telemetry import (
    ExportFailures,
    PrometheusMetrics,
    TelemetryFacade,
    build_tracer,
    configure_logging,
)
from tests.telemetry.wiring import FORBIDDEN, LONG, json_lines, wire

FRAME: Any = b"\x01\x02\x03" * 200


class HouseUnreachableError(Exception):
    """Stands for whatever the observed work may raise."""


class Unexportable:
    """Something no exporter can carry, and whose text must not be trusted either."""

    def __str__(self) -> str:
        raise RuntimeError("never asked for")


def _real_pipeline() -> Telemetry:
    """The facade wired the way the package docstring tells the composition root to."""
    logger = configure_logging(log_format="json", level=LogLevel.DEBUG)
    metrics = PrometheusMetrics()
    tracer = build_tracer(
        service_name="haso-mcp",
        otlp_endpoint=None,
        on_export_failure=ExportFailures(logger, metrics).span_export_failed,
    )
    return TelemetryFacade(logger, tracer, metrics)


def test_bound_context_is_unbound_even_when_the_block_raises() -> None:
    wired = wire()

    with pytest.raises(HouseUnreachableError), wired.telemetry.bound(request_id="request-1"):
        raise HouseUnreachableError
    wired.telemetry.event(LogEvent.SERVER_STOPPING)

    assert "request_id" not in wired.lines[0]


async def test_bound_context_is_kept_apart_between_concurrent_tasks() -> None:
    wired = wire()
    telemetry = wired.telemetry
    kitchen_is_bound, study_has_logged = asyncio.Event(), asyncio.Event()

    async def kitchen() -> None:
        with telemetry.bound(client_id="kitchen-node"):
            kitchen_is_bound.set()
            await study_has_logged.wait()
            telemetry.event(LogEvent.TOOL_CALL_FINISHED)

    async def study() -> None:
        await kitchen_is_bound.wait()
        with telemetry.bound(client_id="study-node"):
            telemetry.event(LogEvent.TOOL_CALL_FINISHED)
        study_has_logged.set()

    async with asyncio.timeout(5):
        await asyncio.gather(kitchen(), study())
    telemetry.event(LogEvent.SERVER_STOPPING)

    assert [line.get("client_id") for line in wired.lines] == ["study-node", "kitchen-node", None]


def test_a_span_carries_its_attributes_and_the_bound_context_and_nests() -> None:
    wired = wire()
    telemetry = wired.telemetry

    with (
        telemetry.bound(request_id="request-1"),
        telemetry.span(SpanName.TOOL_CALL, status=None) as call,
    ):
        with telemetry.span(SpanName.EXECUTOR_CALL, service=HouseService.LIGHT_TURN_ON) as inner:
            inner.set(status=CallStatus.EXECUTED)
        call.set(status=EnvelopeStatus.OK, reason=None)

    executor_call, tool_call = wired.spans()
    assert tool_call.name == "tool.call"
    assert tool_call.attributes == {"request_id": "request-1", "status": "ok"}
    assert tool_call.parent is None
    assert executor_call.name == "executor.call"
    assert executor_call.attributes == {
        "request_id": "request-1",
        "service": "light.turn_on",
        "status": "executed",
    }
    assert executor_call.parent is not None
    assert tool_call.context is not None
    assert executor_call.parent.span_id == tool_call.context.span_id
    assert tool_call.status.status_code is StatusCode.UNSET
    assert trace.get_current_span() is trace.INVALID_SPAN, "the span is no longer current"


def test_an_exception_marks_the_span_failed_with_its_type_name_and_passes_unchanged() -> None:
    wired = wire()
    raised = HouseUnreachableError("lock.front_door did not answer")

    with pytest.raises(HouseUnreachableError) as caught, wired.telemetry.span(SpanName.HA_REQUEST):
        raise raised

    assert caught.value is raised
    (span,) = wired.spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description == "HouseUnreachableError"
    assert span.attributes == {"error.type": "HouseUnreachableError"}
    assert span.events == (), "no exception event: its message could quote anything"
    assert span.end_time is not None


async def test_cancellation_passes_through_a_span_without_marking_it_failed() -> None:
    wired = wire()
    inside = asyncio.Event()

    async def wait_for_a_witness() -> None:
        with wired.telemetry.span(SpanName.CHALLENGE_WAIT):
            inside.set()
            await asyncio.Event().wait()

    waiting = asyncio.create_task(wait_for_a_witness())
    async with asyncio.timeout(5):
        await inside.wait()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    (span,) = wired.spans()
    assert span.status.status_code is StatusCode.UNSET
    assert span.attributes == {}
    assert span.end_time is not None, "the span is still closed"


def test_a_value_no_exporter_can_carry_costs_its_field_not_the_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    telemetry = _real_pipeline()
    strangers: dict[str, Any] = {"thing": Unexportable(), "things": {Unexportable()}}

    telemetry.event(LogEvent.SERVER_STOPPING, mode="standalone", **strangers)

    (line,) = json_lines(capsys)
    assert line["event"] == "server.stopping", "the line survives the slip"
    assert line["mode"] == "standalone"
    assert line["thing"] == "<unsupported Unexportable>"
    assert line["things"] == "<unsupported set>"


def test_a_secret_or_spoken_attribute_never_reaches_a_span() -> None:
    wired = wire()
    secret_and_spoken: Any = FORBIDDEN

    with wired.telemetry.span(SpanName.TOOL_CALL, **secret_and_spoken, reason=None) as span:
        span.set(**secret_and_spoken, Token="elm-cottage-ha-credential", status="ok")

    (finished,) = wired.spans()
    assert finished.attributes == {"status": "ok"}


def test_a_long_or_binary_span_attribute_is_exported_as_its_length() -> None:
    wired = wire()
    too_much: Any = {"error_code": LONG, "services": ["light.turn_on", LONG]}

    with wired.telemetry.span(SpanName.EXECUTOR_CALL, **too_much) as span:
        span.set(audio=FRAME)

    (finished,) = wired.spans()
    assert finished.attributes == {
        "error_code": "<300 characters>",
        "services": ("light.turn_on", "<300 characters>"),
        "audio": "<600 bytes>",
    }


def test_bound_context_passes_the_same_backstop_on_its_way_into_a_span() -> None:
    wired = wire()

    with (
        wired.telemetry.bound(request_id="request-1", token="elm-cottage-ha-credential"),
        wired.telemetry.span(SpanName.HOUSE_SYNC),
    ):
        pass

    (finished,) = wired.spans()
    assert finished.attributes == {"request_id": "request-1"}

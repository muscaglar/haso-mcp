"""What the production facade still refuses when a caller slips: the rules that protect people.

It does not police the catalogue (the recording double does), but a secret, a sentence, audio or
an unbounded label must not get out through it either. Remove a backstop and these go red.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from haso_house.domain.entry_points import Mount
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.telemetry.facade import TelemetryFacade
from haso_house.telemetry.logging import configure_logging
from haso_house.telemetry.metrics import PrometheusMetrics
from haso_house.telemetry.tracing import build_tracer
from tests.telemetry.wiring import FORBIDDEN, LONG, value_of, wire

FAILURES = "haso_telemetry_export_failures_total"
FAILED = "telemetry.export.failed"
FRAME: Any = b"\x01\x02\x03" * 200


class Unexportable:
    """Something no exporter can carry, and whose text must not be trusted either."""

    def __str__(self) -> str:
        raise RuntimeError("never asked for")


def _real_pipeline() -> TelemetryFacade:
    return TelemetryFacade(
        configure_logging(log_format="json", level=LogLevel.DEBUG, log_content=False),
        build_tracer(service_name="haso-mcp", otlp_endpoint=None),
        PrometheusMetrics(),
    )


def test_a_string_offered_for_an_enum_label_is_dropped_reported_and_never_scraped() -> None:
    wired = wire()
    entity_ids: list[Any] = [f"light.kitchen_ceiling_{number}" for number in range(3)]

    for entity_id in entity_ids:
        wired.telemetry.count(MetricName.TOOL_DENIALS, mount=entity_id)
    wired.telemetry.count(MetricName.TOOL_DENIALS, mount=Mount.VOICE)

    scrape = wired.metrics.render().decode()
    assert "kitchen_ceiling" not in scrape
    assert value_of(wired.metrics, "haso_tool_denials_total", mount="voice") == 1.0
    assert value_of(wired.metrics, FAILURES, exporter="metrics") == 3.0
    assert [line["error_type"] for line in wired.lines_named(FAILED)] == ["MetricUsageError"] * 3
    assert "kitchen_ceiling" not in json.dumps(wired.lines)


def test_bytes_passed_as_a_field_are_logged_as_their_length_never_as_their_content(
    capsys: pytest.CaptureFixture[str],
) -> None:
    telemetry = _real_pipeline()
    binary: dict[str, Any] = {"audio": FRAME, "frames": [FRAME, bytearray(FRAME)]}

    telemetry.event(LogEvent.SERVER_STOPPING, **binary)

    (line,) = (json.loads(text) for text in capsys.readouterr().err.splitlines())
    assert line["event"] == "server.stopping"
    assert line["audio"] == "<600 bytes>"
    assert line["frames"] == ["<600 bytes>", "<600 bytes>"]


def test_a_value_no_exporter_can_carry_costs_its_field_not_the_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    telemetry = _real_pipeline()
    strangers: dict[str, Any] = {"thing": Unexportable(), "things": {Unexportable()}}

    telemetry.event(LogEvent.SERVER_STOPPING, mode="standalone", **strangers)

    (line,) = (json.loads(text) for text in capsys.readouterr().err.splitlines())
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

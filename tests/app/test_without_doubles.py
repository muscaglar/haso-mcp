"""What the composition root builds when NO double stands in: the branches production runs.

Every other started container here is handed `FakeHaLink`, `RecordingTelemetry` and a server
double, so these lines would otherwise be built and never run: the real link and its run loop,
the real logger, tracer and `/metrics` page, and what the real HTTP server is told at an exit.
Only the far side stays a double: the WebSocket transport, the clock, and uvicorn itself.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from starlette.types import ASGIApp

from haso_house.ports import LogEvent
from haso_mcp.app import container as container_module
from haso_mcp.app import startup as startup_module
from haso_mcp.voice_server import BusOutboxCue
from tests.app.harness import Elm, Running, calls_of
from tests.ha_link.scripted_transport import ScriptedTransport

TOKEN = "zx-marker-elm-cottage-test-token"
SUPERVISORS_PROXY = "ws://supervisor/core/websocket"
"""Where an add-on reaches Home Assistant: docs/CONTRACTS.md section 10, not configurable."""


@pytest.fixture
def root_logger_restored() -> Generator[None]:
    """`configure_logging` owns the root logger; hand it back to pytest afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level


@pytest.mark.parametrize(
    ("settings", "address"),
    [
        ({}, "wss://homeassistant.invalid/api/websocket"),
        ({"mode": "supervisor"}, SUPERVISORS_PROXY),
    ],
    ids=["standalone", "supervisor"],
)
async def test_the_real_link_is_started_and_takes_the_configured_address_and_credential(
    elm: Elm,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, Any],
    address: str,
) -> None:
    # Built but never started, the server is "healthy" and answers every call house_unavailable.
    (tmp_path / "ha-token").write_text(f"{TOKEN}\n", encoding="utf-8")
    (tmp_path / "ha-token").chmod(0o600)
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    home_assistant = ScriptedTransport()
    the_real_link = dataclasses.replace(elm.overrides(), ha_link=None, transport=home_assistant)

    served = await Running.start(elm, elm.container(tmp_path, the_real_link, **settings))

    assert set(home_assistant.urls) == {address}
    assert home_assistant.sent_of("auth") == [{"type": "auth", "access_token": TOKEN}]
    assert elm.telemetry.events_named(LogEvent.HA_LINK_UP)
    assert TOKEN not in repr(elm.telemetry.events), "the credential goes to the link, and nowhere"
    await served.stop()
    assert home_assistant.open_connections == 0, "the shutdown closed the link it had started"


@pytest.mark.usefixtures("root_logger_restored")
async def test_the_real_telemetry_serves_the_metrics_and_takes_the_level_and_the_trace_endpoint(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # With a telemetry double the page is empty by design, so only this test scrapes a real one.
    real_tracer = startup_module.build_tracer
    exported_to: list[str | None] = []

    def no_exporter(*, otlp_endpoint: str | None, **settings: Any) -> object:
        exported_to.append(otlp_endpoint)  # noted, and built without: nothing leaves this machine
        return real_tracer(otlp_endpoint=None, **settings)

    monkeypatch.setattr(startup_module, "build_tracer", no_exporter)
    the_real_telemetry = dataclasses.replace(elm.overrides(), telemetry=None)
    container = elm.container(
        tmp_path, the_real_telemetry, log_level="debug", otlp_endpoint="http://127.0.0.1:4318"
    )

    served = await Running.start(elm, container)
    async with served.http() as http:
        await http.get("/healthz")
        page = (await http.get("/metrics")).text
    capsys.readouterr()
    logging.getLogger("elm.cottage").debug("a line only `log_level: debug` lets through")
    (line,) = capsys.readouterr().err.splitlines()
    await served.stop()

    assert "\nhaso_contract_version " in page
    assert 'haso_http_requests_total{mount="none",status_class="2xx"} 1.0\n' in page, "/healthz"
    assert (json.loads(line)["level"], json.loads(line)["logger"]) == ("debug", "elm.cottage")
    assert exported_to == ["http://127.0.0.1:4318"]


async def test_the_production_server_is_told_to_end_the_listen_streams_when_an_exit_begins(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A voice node holds a listen stream open for ever. Unless the streams end when SIGTERM
    # arrives, uvicorn waits out its grace period and the supervisor kills what was draining.
    bound: dict[str, object] = {}

    async def uvicorn_at_a_signal(app: ASGIApp, **told: Any) -> None:
        bound.update(app=app, host=told["host"], port=told["port"])
        told["on_exit"]()  # what `serve` does the moment the signal arrives, and then it returns

    monkeypatch.setattr(container_module, "serve", uvicorn_at_a_signal)
    cue_closed = calls_of(monkeypatch, BusOutboxCue, "close")
    the_real_server = dataclasses.replace(elm.overrides(), serve=None)
    container = elm.container(tmp_path, the_real_server, bind_port=8899)

    await container.run()  # the stand-in never starts the app, so no shutdown closes the cue

    assert bound == {"app": container.app, "host": "127.0.0.1", "port": 8899}
    assert cue_closed == ["close"]

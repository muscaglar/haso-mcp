"""The production telemetry of the server `Container` builds, seen as an operator sees it.

Every other server-level harness hands the container a `RecordingTelemetry`, for which an empty
`/metrics` page is the designed answer: the facade, the registry behind `/metrics` and the
export-failure hook then never meet a real request. Here `Overrides.telemetry` stays unset, so
the container wires the production pipeline itself, and what is asserted is what leaves the
process: the scraped page and the JSON lines on standard error.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
from opentelemetry.trace import TracerProvider
from starlette.types import Message

from haso_house.ports import LogLevel
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    Elm,
    FakeHaLink,
    InMemoryOutboxStore,
    SequentialIdSource,
    elm_cottage,
    elm_policy,
)
from haso_mcp.app.container import Container, Overrides
from haso_mcp.config import Settings
from tests.e2e.harness import SETTLED_S, WAIT_S, Cottage, act, turn
from tests.telemetry.wiring import COLLECTOR, ScriptedExporter, json_lines, samples_of

TRANSCRIPT = "turn the big kitchen light on would you"
NOWHERE = Path("elm-cottage-is-in-memory")


@dataclass(slots=True)
class ObservedCottage(Cottage):
    """Elm Cottage behind a server that was handed every double EXCEPT a telemetry."""

    otlp_endpoint: str | None = None
    log_level: LogLevel = LogLevel.INFO

    def __post_init__(self) -> None:
        self.house = elm_cottage(self.clock)
        self.link = FakeHaLink(self.house, self.clock)
        settings = Settings(
            mode="standalone",
            ha_url="wss://homeassistant.invalid/api/websocket",
            ha_token_file=NOWHERE / "ha-token",
            policy_file=NOWHERE / "policy.yaml",
            clients_file=NOWHERE / "clients.yaml",
            data_dir=NOWHERE,
            otlp_endpoint=self.otlp_endpoint,
            log_level=self.log_level,
        )
        overrides = Overrides(
            ha_link=self.link,
            clock=self.clock,
            ids=SequentialIdSource(),
            audit=self.audit,
            outbox_store=InMemoryOutboxStore(),
            key_source=self.keys,
            policy=elm_policy(),
        )
        self.app = Container(settings, overrides).app

    async def scrape(self) -> str:
        """GET /metrics, as a Prometheus without any key does."""
        async with self.http(None) as http:
            response = await http.get("/metrics")
        assert response.status_code == 200
        return response.text


@contextlib.asynccontextmanager
async def _serving(cottage: ObservedCottage) -> AsyncGenerator[ObservedCottage]:
    """Drive the app's lifespan as a server does, inside one task (see `open_cottage`)."""
    inbox: asyncio.Queue[Message] = asyncio.Queue()
    answers: asyncio.Queue[Message] = asyncio.Queue()
    inbox.put_nowait({"type": "lifespan.startup"})
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    lifespan = asyncio.ensure_future(cottage.app(scope, inbox.get, answers.put))
    try:
        started = await asyncio.wait_for(answers.get(), WAIT_S)
        assert started["type"] == "lifespan.startup.complete", started
        await cottage.clock.advance(SETTLED_S)
        yield cottage
    finally:
        inbox.put_nowait({"type": "lifespan.shutdown"})
        await asyncio.wait_for(lifespan, WAIT_S)


def _value(page: str, name: str, **labels: str) -> float | None:
    """The value of the one series `name{labels}` on the page; None when the page has no such."""
    found = [s.value for s in samples_of(page) if s.name == name and s.labels == labels]
    assert len(found) <= 1, f"{name}{labels} is ambiguous: {found}"
    return found[0] if found else None


async def test_a_real_call_is_on_the_scraped_page_and_in_the_log_with_nothing_personal_in_either(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stranger = "a-key-this-house-never-issued"
    lights_on = act("turn_on", ids=[Elm.kitchen_ceiling])

    async with _serving(ObservedCottage()) as cottage:
        capsys.readouterr()  # start-up is not what this test is about
        done = await cottage.call(
            KITCHEN_NODE_KEY, "act", lights_on, claims=turn(transcript=TRANSCRIPT)
        )
        turned_away = await cottage.call(stranger, "act", lights_on)
        page = await cottage.scrape()
        written = capsys.readouterr().err

    assert done.outcome == ("ok", None)
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"
    assert turned_away.http_status == 401
    # The page an operator's Prometheus reads is the registry the facade counted into.
    voice_act = {"tool": "act", "status": "ok", "client_kind": "voice"}
    assert _value(page, "haso_tool_calls_total", **voice_act) == 1.0
    assert _value(page, "haso_http_requests_total", mount="voice", status_class="2xx") == 1.0
    assert _value(page, "haso_http_requests_total", mount="voice", status_class="4xx") == 1.0
    # One request tells one story: every line of the call carries who asked and which request.
    lines = [json.loads(line) for line in written.splitlines()]
    of_the_call = [line for line in lines if line.get("tool") == "act"]
    assert {"policy.decision", "executor.finished", "tool.call.finished"} <= {
        line["event"] for line in of_the_call
    }
    assert {(line["request_id"], line["client_id"]) for line in of_the_call} == {
        (of_the_call[0]["request_id"], "kitchen-node")
    }
    (failed,) = [line for line in lines if line["event"] == "auth.failed"]
    assert (failed["level"], failed["failure"]) == ("warning", "unknown_key")
    assert "client_id" not in failed, "nobody was authenticated, so nobody is named"
    for personal in ("kitchen_ceiling", KITCHEN_NODE_KEY, stranger, TRANSCRIPT):
        assert personal not in page
        assert personal not in written


async def test_no_outbox_address_is_in_the_log_at_debug_even_with_a_client_of_an_older_protocol(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Such a client is answered as an event stream, and the library that writes it logs each
    # chunk at debug: an answer that is short enough passed the redaction whole.
    asks = {
        "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"
    }  # fmt: skip

    async with _serving(ObservedCottage(log_level=LogLevel.DEBUG)) as cottage:
        uri = await cottage.outbox_uri(KITCHEN_NODE_KEY)
        read = {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}}
        async with cottage.http(KITCHEN_NODE_KEY) as http:
            answer = await http.post("/voice/mcp", json=read, headers=asks)
        written = capsys.readouterr().err

    assert answer.headers["content-type"].startswith("text/event-stream") and uri in answer.text
    assert '"level": "debug"' in written
    assert uri.rsplit("/", 1)[1] not in written


async def test_a_collector_that_is_down_is_counted_and_logged_by_the_server_and_costs_no_call(
    capsys: pytest.CaptureFixture[str],
    otlp_installed: list[ScriptedExporter],
    registered_providers: list[TracerProvider],
) -> None:
    async with _serving(ObservedCottage(otlp_endpoint=COLLECTOR)) as cottage:
        (collector,) = otlp_installed
        collector.answer = ConnectionRefusedError("collector.example refused")
        (provider,) = registered_providers
        assert isinstance(provider, SdkTracerProvider)
        capsys.readouterr()

        done = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling])
        )
        provider.force_flush()  # the batch thread sends what the call left behind, now
        page = await cottage.scrape()
        provider.shutdown()

    assert done.outcome == ("ok", None)
    assert (_value(page, "haso_telemetry_export_failures_total", exporter="traces") or 0.0) >= 1.0
    reported = [line for line in json_lines(capsys) if line["event"] == "telemetry.export.failed"]
    assert [(line["exporter"], line["error_type"]) for line in reported] == [
        ("traces", "ConnectionRefusedError")
    ], "once per outage, however many batches were refused"

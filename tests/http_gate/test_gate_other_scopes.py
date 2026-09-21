"""Connections that are not HTTP requests: `lifespan` passes, a WebSocket is closed."""

from __future__ import annotations

from starlette.types import Message

from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.http_gate.conftest import GateFactory
from tests.http_gate.inner_app import ScriptedApp


async def test_lifespan_passes_through_untouched_and_unobserved(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp()
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        sent.append(message)

    await gate_over(app)({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)

    assert app.calls == 1
    assert telemetry.spans == [] and telemetry.metrics == []


async def test_a_websocket_is_closed_before_the_app_sees_it(gate_over: GateFactory) -> None:
    app = ScriptedApp()
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await gate_over(app)({"type": "websocket", "path": "/voice/mcp", "headers": []}, receive, send)

    assert app.calls == 0
    assert sent == [{"type": "websocket.close", "code": 1008}]

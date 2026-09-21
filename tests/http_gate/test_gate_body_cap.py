"""The body cap: no request body over `max_body_bytes` reaches the app, honest length or not.

A length the client declares is refused before the app is called. A body that turns out longer
than it said (or said nothing) is cut off while the app reads it, and the gate answers 413 in the
app's place.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from starlette.types import Message, Receive, Scope, Send

from haso_house.domain.entry_points import Mount
from haso_house.ports.telemetry_labels import GateRule
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.gate import GateSettings, PreAuthGate
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import (
    HOST_HEADER,
    KEY_HEADER,
    LOCAL_PEER,
    SETTINGS,
    bearer,
    browser,
    drive,
    http_scope,
    refusals,
)
from tests.http_gate.inner_app import (
    AnswersBeforeReadingApp,
    ClientWentAwayError,
    KeyedApp,
    ScriptedApp,
)


async def test_a_declared_body_over_the_cap_is_answered_413_and_never_reaches_the_app(
    gate: PreAuthGate, app: KeyedApp, telemetry: RecordingTelemetry
) -> None:
    async with browser(gate) as http:
        response = await http.post(
            "/voice/mcp",
            headers=bearer(KITCHEN_NODE_KEY),
            content=b"x" * (SETTINGS.max_body_bytes + 1),
        )

    assert response.status_code == 413
    assert app.calls == 0
    assert refusals(telemetry) == [(Mount.VOICE, GateRule.BODY_TOO_LARGE)]


async def test_a_body_of_exactly_the_cap_is_served_whole(gate: PreAuthGate, app: KeyedApp) -> None:
    body = b"x" * SETTINGS.max_body_bytes
    async with browser(gate) as http:
        response = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY), content=body)

    assert response.status_code == 200
    assert app.bodies[0].data == body


@pytest.mark.parametrize(
    "length", [b"ten", b"+5", b"-1", b"1_0", b"", b"1" * 13, b"9" * 5000, b"\xb2"]
)
async def test_a_content_length_the_gate_cannot_read_counts_as_over_the_cap(
    gate: PreAuthGate, app: KeyedApp, length: bytes
) -> None:
    answer = await drive(gate, headers=[HOST_HEADER, KEY_HEADER, (b"content-length", length)])

    assert answer.status == 413
    assert app.calls == 0


async def test_every_content_length_has_to_fit(gate: PreAuthGate, app: KeyedApp) -> None:
    lengths = [(b"content-length", b"2"), (b"content-length", b"99999999")]

    answer = await drive(gate, headers=[HOST_HEADER, KEY_HEADER, *lengths])

    assert answer.status == 413
    assert app.calls == 0


@pytest.mark.parametrize("on_disconnect", ["crash", "return"])
async def test_a_body_without_a_content_length_is_cut_off_at_the_cap(
    gate_over: GateFactory, telemetry: RecordingTelemetry, on_disconnect: str
) -> None:
    app = ScriptedApp(on_disconnect=on_disconnect)
    gate = gate_over(app, GateSettings(allowed_hosts=SETTINGS.allowed_hosts, max_body_bytes=10))

    answer = await drive(gate, headers=[HOST_HEADER], chunks=[b"12345", b"67890", b"!", b"more"])

    assert answer.status == 413
    assert app.bodies[0].disconnected
    assert app.bodies[0].data == b"1234567890"
    statuses = [m["status"] for m in answer.messages if m["type"] == "http.response.start"]
    assert statuses == [413], "whatever the app tried to answer was dropped"
    assert refusals(telemetry) == [(Mount.VOICE, GateRule.BODY_TOO_LARGE)]


async def test_a_content_length_that_lies_is_cut_off_at_the_cap_all_the_same(
    gate_over: GateFactory,
) -> None:
    app = ScriptedApp()
    gate = gate_over(app, GateSettings(allowed_hosts=SETTINGS.allowed_hosts, max_body_bytes=10))
    honest_looking = [HOST_HEADER, (b"content-length", b"4")]

    answer = await drive(gate, headers=honest_looking, chunks=[b"1234", b"5678901"])

    assert answer.status == 413
    assert len(app.bodies[0].data) <= 10


async def test_a_streamed_upload_over_the_cap_is_answered_413_over_http(
    gate: PreAuthGate, app: KeyedApp
) -> None:
    async def upload() -> AsyncIterator[bytes]:  # a generator makes the client send chunks
        for _ in range(9):
            yield b"x" * 8192

    async with browser(gate) as http:
        response = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY), content=upload())

    assert response.status_code == 413
    assert len(app.bodies[0].data) <= SETTINGS.max_body_bytes


async def test_once_the_app_has_begun_to_answer_the_gate_does_not_answer_on_top_of_it(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    app = AnswersBeforeReadingApp()
    gate = gate_over(app, GateSettings(allowed_hosts=SETTINGS.allowed_hosts, max_body_bytes=1))
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"123", "more_body": True}

    async def send(message: Message) -> None:
        sent.append(message)

    with pytest.raises(ClientWentAwayError):
        await gate(http_scope("/voice/mcp", [HOST_HEADER], LOCAL_PEER), receive, send)

    assert [message.get("status") for message in sent] == [200]
    assert app.bodies[0].disconnected
    assert refusals(telemetry) == []


async def test_an_app_that_keeps_listening_after_the_cut_is_told_again_that_the_client_is_gone(
    gate_over: GateFactory,
) -> None:
    heard: list[str] = []

    async def listens_twice(scope: Scope, receive: Receive, send: Send) -> None:
        heard.extend([(await receive())["type"], (await receive())["type"]])

    gate = gate_over(
        listens_twice, GateSettings(allowed_hosts=SETTINGS.allowed_hosts, max_body_bytes=1)
    )

    answer = await drive(gate, headers=[HOST_HEADER], chunks=[b"12", b"never handed over"])

    assert heard == ["http.disconnect", "http.disconnect"]
    assert answer.status == 413


async def test_a_client_that_really_goes_away_is_not_mistaken_for_a_body_over_the_cap(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp(on_disconnect="return")

    answer = await drive(gate_over(app), headers=[HOST_HEADER], chunks=[])

    assert app.bodies[0].disconnected
    assert answer.status is None
    assert refusals(telemetry) == []

"""Which answers the gate accounts for: every one a client got, however the app ended afterwards.

The back-off count and the journal belong to the ANSWER, not to the app's clean return. An app
that sends its 401 and then crashes, or is cancelled, has still turned a caller away; were those
answers skipped, any fault after the answer would switch the back-off and the audit trail off.
A 401 from a path outside the mounts, on the other hand, is nobody's failed authentication.
"""

from __future__ import annotations

import asyncio

import pytest
from starlette.types import Receive, Scope, Send

from haso_house.domain.audit import AuditEvent
from haso_house.domain.entry_points import Mount
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import AuthFailure, GateRule
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import drive, refusals
from tests.http_gate.inner_app import ScriptedApp, answer, read_body


def failures(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    """The (mount, failure) of every `auth.failed` line, in order."""
    lines = telemetry.events_named(LogEvent.AUTH_FAILED)
    return [(line.fields["mount"], line.fields["failure"]) for line in lines]


async def test_a_401_followed_by_a_crash_of_the_app_is_still_counted_journaled_and_raised(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp(status=401, error_after_answer=RuntimeError("after the answer"))
    gate = gate_over(app)

    for _ in range(5):
        with pytest.raises(RuntimeError, match="after the answer"):
            await drive(gate)

    assert failures(telemetry) == [(Mount.VOICE, AuthFailure.MISSING)] * 5, "once per answer"
    assert telemetry.total(MetricName.AUTH_FAILURES) == 5
    assert [(record.event, record.count) for record in audit.records] == [
        (AuditEvent.MISSING_KEY, 1)
    ]
    assert len(telemetry.events_named(LogEvent.AUTH_BACKOFF)) == 1

    turned_away = await drive(gate)

    assert turned_away.status == 429
    assert app.calls == 5, "the five 401 answers counted: the sixth request is backed off"
    assert refusals(telemetry) == [(Mount.VOICE, GateRule.BACKOFF)]


async def test_a_401_followed_by_cancellation_is_still_counted_and_journaled(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    answered = asyncio.Event()

    async def answers_401_and_lingers(scope: Scope, receive: Receive, send: Send) -> None:
        await read_body(receive)
        await answer(send, 401)
        answered.set()
        await asyncio.Event().wait()

    gate = gate_over(answers_401_and_lingers)
    for _ in range(5):
        answered.clear()
        request = asyncio.ensure_future(drive(gate))
        await answered.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    assert failures(telemetry) == [(Mount.VOICE, AuthFailure.MISSING)] * 5
    assert [record.count for record in audit.records] == [1]
    assert (await drive(gate)).status == 429, "cancelled or not, those were five 401 answers"


async def test_a_crash_before_any_answer_is_nobodys_authentication_failure(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    gate = gate_over(ScriptedApp(error=RuntimeError("a bug behind the gate")))

    with pytest.raises(RuntimeError):
        await drive(gate)

    assert failures(telemetry) == [] and audit.records == []


async def test_a_401_outside_the_mounts_counts_towards_nothing(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp(status=401)  # answers 401 everywhere, also where nobody authenticates
    gate = gate_over(app)

    elsewhere = [(await drive(gate, "/elsewhere")).status for _ in range(20)]
    on_the_mount = await drive(gate, "/voice/mcp")

    assert elsewhere == [401] * 20
    assert on_the_mount.status == 401, "answered by the app: those twenty backed nobody off"
    assert app.calls == 21
    assert telemetry.events_named(LogEvent.AUTH_BACKOFF) == []
    assert failures(telemetry) == [(Mount.VOICE, AuthFailure.MISSING)], "only the mount's 401"
    assert len(audit.records) == 1

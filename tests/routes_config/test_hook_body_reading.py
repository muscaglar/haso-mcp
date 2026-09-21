"""How the hook waits for a body: for a bounded time, and never for a caller who has left.

A body that stalls is an unusable request: admitted, concluded and answered 400. A caller who
hangs up, or whose body the gate cut short, ABANDONED the call: nothing is charged, nothing is
audited, and the hook does not claim to have answered.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from starlette.types import Message, Receive, Scope, Send

from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.testing.elm_cottage import AUTOMATIONS_KEY
from haso_mcp.routes import BODY_READ_TIMEOUT_S
from tests.routes_config.hook_harness import HOOK, HookHarness, behind_a_body_cap

INVALID = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
WITH_KEY = {"Authorization": f"Bearer {AUTOMATIONS_KEY}"}


async def _stalled(first: bytes, never: asyncio.Event) -> AsyncIterator[bytes]:
    yield first
    await never.wait()


def _not_accounted_for(harness: HookHarness) -> bool:
    return (
        harness.announce.calls == []
        and harness.guard.admitted == []
        and harness.guard.concluded == []
        and harness.telemetry.events == []
    )


async def test_a_body_that_never_arrives_is_given_up_on_and_answered_400(
    harness: HookHarness,
) -> None:
    body = _stalled(b'{"target": "kitchen-node", ', asyncio.Event())

    async with harness.http() as http:
        request = asyncio.ensure_future(http.post(HOOK, content=body, headers=WITH_KEY))
        await harness.clock.advance(BODY_READ_TIMEOUT_S - 1)
        assert not request.done()
        await harness.clock.advance(1)
        response = await asyncio.wait_for(request, timeout=5)

    assert response.status_code == 400
    assert ToolEnvelope.from_wire(response.json()) == INVALID
    assert harness.announce.calls == []
    assert [conclusion.envelope for conclusion in harness.guard.concluded] == [INVALID]
    assert harness.clock.sleepers == 0


async def test_a_refused_call_is_timed_from_before_its_body_was_waited_for(
    harness: HookHarness,
) -> None:
    await harness.clock.advance(90)
    began = harness.clock.monotonic()

    async with harness.http() as http:
        body = _stalled(b"{", asyncio.Event())
        request = asyncio.ensure_future(http.post(HOOK, content=body, headers=WITH_KEY))
        await harness.clock.advance(BODY_READ_TIMEOUT_S)
        await asyncio.wait_for(request, timeout=5)

    # What the guard turns into `duration_ms` and the call-duration histogram.
    assert harness.guard.started == [began]
    assert harness.clock.monotonic() - began == BODY_READ_TIMEOUT_S


async def test_a_read_that_is_given_up_on_has_stopped_before_the_hook_answers(
    harness: HookHarness,
) -> None:
    routes = harness.app
    never = asyncio.Event()
    stopped = False
    stopped_when_answering: list[bool] = []

    async def watched(scope: Scope, receive: Receive, send: Send) -> None:
        async def never_arrives() -> Message:
            nonlocal stopped
            try:
                await never.wait()
            finally:
                stopped = True
            return {"type": "http.disconnect"}

        async def answer(message: Message) -> None:
            if message["type"] == "http.response.start":
                stopped_when_answering.append(stopped)
            await send(message)

        await routes(scope, never_arrives, answer)

    harness.app = watched

    async with harness.http() as http:
        request = asyncio.ensure_future(http.post(HOOK, content=b"{}", headers=WITH_KEY))
        await harness.clock.advance(BODY_READ_TIMEOUT_S)
        response = await asyncio.wait_for(request, timeout=5)

    # The read is a task the call OWNS: cancelled and awaited, never left to end by itself.
    assert response.status_code == 400
    assert stopped_when_answering == [True]


async def test_cancelling_a_call_that_waits_for_its_body_leaves_nothing_running(
    harness: HookHarness,
) -> None:
    async with harness.http() as http:
        body = _stalled(b"{", asyncio.Event())
        request = asyncio.ensure_future(http.post(HOOK, content=body, headers=WITH_KEY))
        await harness.clock.advance(1)
        assert harness.clock.sleepers == 1

        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    assert harness.clock.sleepers == 0
    assert harness.guard.concluded == []
    assert harness.announce.calls == []


async def test_a_caller_that_hangs_up_mid_body_abandoned_the_call_and_is_not_accounted_for(
    harness: HookHarness,
) -> None:
    routes = harness.app

    async def hung_up(scope: Scope, receive: Receive, send: Send) -> None:
        async def disconnected() -> Message:
            return {"type": "http.disconnect"}

        await routes(scope, disconnected, send)

    harness.app = hung_up

    response = await harness.post()

    # docs/CONTRACTS.md section 9: "A call the client abandoned has no `tool_call` record." It
    # costs no rate-limit token either, and the hook does not log that it answered.
    assert (response.status_code, response.content) == (400, b"")
    assert _not_accounted_for(harness)
    (span,) = harness.telemetry.spans_named(SpanName.HOOK_ANNOUNCE)
    assert span.error_type == "ClientDisconnect"
    assert span.finished
    assert harness.clock.sleepers == 0


async def test_a_body_the_gate_cut_short_is_the_gates_413_and_nothing_the_hook_accounts_for(
    harness: HookHarness,
) -> None:
    harness.app = behind_a_body_cap(harness.app, limit=64)

    response = await harness.post({"target": "kitchen-node", "text": "x" * 200})

    assert response.status_code == 413
    assert _not_accounted_for(harness)
    assert harness.telemetry.events_named(LogEvent.HOOK_ANNOUNCE) == []


async def test_a_body_under_the_gates_cap_is_served_as_usual(harness: HookHarness) -> None:
    harness.app = behind_a_body_cap(harness.app, limit=4096)

    response = await harness.post()

    assert response.status_code == 202
    assert len(harness.announce.calls) == 1

"""What the hook makes of a body, and how it waits for one.

A usable body is a draft for the use case. An unusable body never reaches the use case, so the
hook itself admits it (it costs a rate-limit token) and concludes it (it is audited) before
answering 400; a body that stalls is unusable too, after a bounded wait. A caller who hangs up,
or whose body the gate cut short, ABANDONED the call: nothing is charged, nothing is audited,
and the hook does not claim to have answered.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from starlette.types import Message, Receive, Scope, Send

from haso_house.domain import (
    MAX_ANNOUNCEMENT_LENGTH,
    MAX_ANNOUNCEMENT_TTL_S,
    EntryPoint,
    OutboxPriority,
    ReasonCode,
    ToolEnvelope,
)
from haso_house.ports import LogEvent, SpanName
from haso_house.testing import AUTOMATIONS_KEY
from haso_mcp.routes import BODY_READ_TIMEOUT_S, MAX_TARGET_LENGTH, parse_announcement
from tests.routes_config.harness import HOOK, WASHING_DONE, HookHarness, behind_a_body_cap

INVALID = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
MARKER = "zx-marker-what-the-automation-sent"


def _body(**changes: object) -> bytes:
    return json.dumps({**WASHING_DONE, **changes}).encode()


UNUSABLE = {
    "malformed-json": b"{this is not json",
    "empty": b"",
    "not-utf8": b'{"target": "kitchen-node", "text": "\xff\xfe"}',
    "a-list": b'["kitchen-node", "Dinner is ready."]',
    "a-string": b'"Dinner is ready."',
    "nested-too-deep": b"[" * 60_000,
    "no-target": b'{"text": "Dinner is ready."}',
    "no-text": b'{"target": "kitchen-node"}',
    "empty-target": _body(target=""),
    "target-not-text": _body(target=7),
    "target-longer-than-an-id": _body(target="n" * (MAX_TARGET_LENGTH + 1)),
    "target-lone-surrogate": b'{"target": "kitchen-\\ud800", "text": "Dinner is ready."}',
    "text-not-text": _body(text=["Dinner", "is", "ready."]),
    "blank-text": _body(text="   "),
    "text-lone-surrogate-escaped": b'{"target": "kitchen-node", "text": "Dinner \\udc00"}',
    "text-lone-surrogate-bytes": b'{"target": "kitchen-node", "text": "Dinner \xed\xa0\x80"}',
    "text-over-300": _body(text="x" * (MAX_ANNOUNCEMENT_LENGTH + 1)),
    "ttl-over-3600": _body(ttl_s=MAX_ANNOUNCEMENT_TTL_S + 1),
    "ttl-zero": _body(ttl_s=0),
    "ttl-negative": _body(ttl_s=-5),
    "ttl-text": _body(ttl_s="300"),
    "ttl-flag": _body(ttl_s=True),
    "ttl-null": _body(ttl_s=None),
    "ttl-not-a-number": b'{"target": "kitchen-node", "text": "Hi.", "ttl_s": NaN}',
    "ttl-infinite": b'{"target": "kitchen-node", "text": "Hi.", "ttl_s": Infinity}',
    "ttl-absurd": b'{"target": "kitchen-node", "text": "Hi.", "ttl_s": ' + b"9" * 400 + b"}",
    "priority-unknown": _body(priority="urgent"),
    "priority-not-text": _body(priority=["high"]),
    "priority-null": _body(priority=None),
    "unknown-field": _body(ttl=60),
}


@pytest.mark.parametrize("raw", UNUSABLE.values(), ids=UNUSABLE.keys())
async def test_an_unusable_body_is_400_after_being_admitted_and_concluded(
    harness: HookHarness, raw: bytes
) -> None:
    response = await harness.post(raw=raw)

    assert response.status_code == 400
    assert ToolEnvelope.from_wire(response.json()) == INVALID
    assert harness.announce.calls == []
    ((admitted, charged),) = harness.guard.admitted
    assert charged is True
    assert admitted.tool is EntryPoint.HOOK_ANNOUNCE
    assert admitted.client.client_id == "house-automations"
    (conclusion,) = harness.guard.concluded
    assert conclusion.ctx is admitted
    assert conclusion.envelope == INVALID
    assert conclusion.text is None


async def test_an_unusable_body_from_an_empty_bucket_is_429_not_400(harness: HookHarness) -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 4.5})
    harness.guard.refusal = limited

    response = await harness.post(raw=b"{this is not json")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "5"
    assert ToolEnvelope.from_wire(response.json()) == limited
    assert [conclusion.envelope for conclusion in harness.guard.concluded] == [limited]


async def test_a_usable_body_is_left_to_the_use_case_to_admit_and_conclude(
    harness: HookHarness,
) -> None:
    response = await harness.post()

    assert response.status_code == 202
    assert len(harness.announce.calls) == 1
    assert harness.guard.admitted == []
    assert harness.guard.concluded == []


async def test_absent_options_take_the_documented_defaults(harness: HookHarness) -> None:
    await harness.post(WASHING_DONE)

    ((_, draft),) = harness.announce.calls
    assert draft.target == "kitchen-node"
    assert draft.text == "The washing machine has finished."
    assert draft.priority is OutboxPriority.NORMAL
    assert draft.ttl_s == 300.0


async def test_the_limits_themselves_are_accepted(harness: HookHarness) -> None:
    longest = "x" * MAX_ANNOUNCEMENT_LENGTH
    longest_id = "n" * MAX_TARGET_LENGTH

    response = await harness.post(
        {"target": longest_id, "text": longest, "priority": "high", "ttl_s": 3600}
    )

    assert response.status_code == 202
    ((_, draft),) = harness.announce.calls
    assert draft.target == longest_id
    assert draft.text == longest
    assert draft.priority is OutboxPriority.HIGH
    assert draft.ttl_s == MAX_ANNOUNCEMENT_TTL_S


async def test_the_refusal_never_repeats_what_was_sent(harness: HookHarness) -> None:
    response = await harness.post({"target": MARKER, "text": MARKER, "priority": MARKER})

    assert response.status_code == 400
    assert MARKER not in response.text
    assert MARKER not in repr(harness.guard.concluded)


async def test_text_outside_ascii_is_ordinary_text(harness: HookHarness) -> None:
    words = "Der Kuchen ist fertig \N{BIRTHDAY CAKE}"

    response = await harness.post({"target": "kitchen-node", "text": words})

    assert response.status_code == 202
    assert harness.announce.calls[0][1].text == words


def test_every_draft_the_parser_lets_through_can_be_written_to_a_nodes_outbox() -> None:
    # `json` decodes a lone surrogate without complaint; nothing downstream can encode one.
    assert parse_announcement(b'{"target": "kitchen-node", "text": "\\ud83c\\udf82"}') is not None
    assert parse_announcement(b'{"target": "kitchen-node", "text": "\\ud83c"}') is None


def test_parse_announcement_answers_none_for_a_body_that_never_came() -> None:
    assert parse_announcement(None) is None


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
    assert [c.started for c in harness.guard.concluded] == [began]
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

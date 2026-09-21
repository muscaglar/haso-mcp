"""The table of docs/CONTRACTS.md section 6: each envelope of the use case and its HTTP status."""

from __future__ import annotations

import httpx2
import pytest

from haso_house.domain.envelope import REASON_STATUS, EnvelopeStatus, ToolEnvelope
from haso_house.domain.json_types import JsonObject
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.testing.elm_cottage import AUTOMATIONS_KEY
from haso_mcp.routes import HTTP_STATUS_OF
from tests.routes_config.hook_harness import BASE_URL, HOOK, WASHING_DONE, HookHarness

CRASH_MARKER = "zx-marker-inside-an-exception-message"

DOCUMENTED = {
    ReasonCode.INVALID_ARGUMENTS: 400,
    ReasonCode.SCOPE_MISSING: 403,
    ReasonCode.CLIENT_SUSPENDED: 403,
    ReasonCode.UNKNOWN_CLIENT: 404,
    ReasonCode.RATE_LIMITED: 429,
    ReasonCode.OUTBOX_FULL: 429,
    ReasonCode.HOUSE_UNAVAILABLE: 503,
}


async def test_a_queued_announcement_is_202_with_the_item_id(harness: HookHarness) -> None:
    harness.announce.answer = ToolEnvelope.ok(detail={"id": "item-41"})

    response = await harness.post()

    assert response.status_code == 202
    assert response.json() == {"contract": 1, "status": "ok", "detail": {"id": "item-41"}}
    assert "retry-after" not in response.headers


@pytest.mark.parametrize(("reason", "status"), sorted(DOCUMENTED.items()))
async def test_every_documented_refusal_has_its_status_and_the_envelope_as_body(
    harness: HookHarness, reason: ReasonCode, status: int
) -> None:
    harness.announce.answer = ToolEnvelope.because(reason)

    response = await harness.post()

    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    assert ToolEnvelope.from_wire(response.json()) == harness.announce.answer
    assert response.json() == harness.announce.answer.to_wire()


@pytest.mark.parametrize(
    ("retry_after_s", "header"),
    [(2.0, "2"), (12.3, "13"), (0.2, "1"), (0, "1"), (7, "7")],
)
async def test_rate_limited_carries_retry_after_in_whole_seconds_rounded_up(
    harness: HookHarness, retry_after_s: float, header: str
) -> None:
    harness.announce.answer = ToolEnvelope.because(
        ReasonCode.RATE_LIMITED, detail={"retry_after_s": retry_after_s}
    )

    response = await harness.post()

    assert response.status_code == 429
    assert response.headers["retry-after"] == header
    assert response.json()["detail"] == {"retry_after_s": retry_after_s}


@pytest.mark.parametrize(
    "detail",
    [None, {}, {"retry_after_s": "soon"}, {"retry_after_s": True}],
    ids=["no-detail", "empty", "text", "flag"],
)
async def test_retry_after_is_left_out_when_the_detail_holds_no_number(
    harness: HookHarness, detail: JsonObject | None
) -> None:
    harness.announce.answer = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail=detail)

    response = await harness.post()

    assert response.status_code == 429
    assert "retry-after" not in response.headers


async def test_a_full_outbox_is_429_without_retry_after(harness: HookHarness) -> None:
    harness.announce.answer = ToolEnvelope.because(
        ReasonCode.OUTBOX_FULL, detail={"retry_after_s": 30}
    )

    response = await harness.post()

    assert response.status_code == 429
    assert "retry-after" not in response.headers


def test_the_status_table_covers_every_reason_code_and_cannot_be_changed() -> None:
    assert set(HTTP_STATUS_OF) == set(ReasonCode)
    for reason, status in DOCUMENTED.items():
        assert HTTP_STATUS_OF[reason] == status
    with pytest.raises(TypeError):
        HTTP_STATUS_OF[ReasonCode.UNKNOWN_CLIENT] = 200  # type: ignore[index]  # read-only on purpose


def test_an_undocumented_reason_is_never_blamed_on_the_caller() -> None:
    for reason in set(ReasonCode) - set(DOCUMENTED):
        unavailable = REASON_STATUS[reason] is EnvelopeStatus.UNAVAILABLE
        assert HTTP_STATUS_OF[reason] == (503 if unavailable else 500), reason


async def test_a_store_failure_other_than_the_documented_one_is_still_503(
    harness: HookHarness,
) -> None:
    harness.announce.answer = ToolEnvelope.because(ReasonCode.AUDIT_UNAVAILABLE)

    response = await harness.post()

    assert response.status_code == 503
    assert response.json()["reason"] == "audit_unavailable"


async def test_a_crash_in_the_use_case_is_logged_once_by_its_type_and_not_swallowed(
    harness: HookHarness,
) -> None:
    harness.announce.crash = RuntimeError(f"a bug in a use case, holding {CRASH_MARKER}")

    with pytest.raises(RuntimeError, match="a bug in a use case"):
        await harness.post()

    (span,) = harness.telemetry.spans_named(SpanName.HOOK_ANNOUNCE)
    assert span.error_type == "RuntimeError"
    assert span.finished
    # Tracing is off by default, so the error line is what an operator gets to see. It carries
    # the caller's context and the exception's class, never its message.
    (line,) = harness.telemetry.events
    assert line.event is LogEvent.TOOL_CALL_CRASHED
    assert line.level is LogLevel.ERROR
    assert line.fields == {"error_type": "RuntimeError"}
    assert line.context["request_id"] == "request-1"
    assert line.context["client_id"] == "house-automations"
    assert line.context["tool"] == "hook_announce"
    assert CRASH_MARKER not in repr((harness.telemetry.events, harness.telemetry.spans))


async def test_a_crash_is_a_500_and_the_next_call_is_served(harness: HookHarness) -> None:
    harness.announce.crash = RuntimeError(f"a bug in a use case, holding {CRASH_MARKER}")
    transport = httpx2.ASGITransport(app=harness.app, raise_app_exceptions=False)

    async with httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as http:
        crashed = await http.post(
            HOOK, json=WASHING_DONE, headers={"Authorization": f"Bearer {AUTOMATIONS_KEY}"}
        )
    harness.announce.crash = None
    served = await harness.post()

    assert crashed.status_code == 500
    assert CRASH_MARKER not in crashed.text
    assert served.status_code == 202

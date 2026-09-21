"""Every confirmation state that is refused is reported, once, and never reaches a handler.

`confirmation.state.rejected` is an event worth an alert: a state was forged, swapped between
tools or clients, or replayed after its seal ran out. The SDK refuses most of those only AFTER
its codec has unsealed the token, so the report is made around the SDK's boundary. These tests
run the real `RequestStateBoundary` inside it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import mcp.server.request_state
import pytest
from mcp import types
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError

from haso_house.domain.challenges import STATE_SEAL_TTL_S
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import StateRejection
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.confirmation import InvalidConfirmationState, read_round
from tests.mcp_plumbing.state_rounds import DIM, OTHER_KEY, PLAINTEXT, Rounds, as_client, call

MODERN = "2026-07-28"


def assert_reported_once(telemetry: RecordingTelemetry, cause: StateRejection) -> None:
    """Exactly one warning and one count, holding the cause and nothing a client sent."""
    (event,) = telemetry.events
    assert (event.event, event.level) == (LogEvent.CONFIRMATION_STATE_REJECTED, LogLevel.WARNING)
    assert event.fields == {"cause": cause}
    assert telemetry.total(MetricName.STATE_REJECTIONS, cause=cause) == 1
    assert telemetry.total(MetricName.STATE_REJECTIONS) == 1


def wire_error(refusal: pytest.ExceptionInfo[MCPError]) -> tuple[int, str, object]:
    return refusal.value.code, refusal.value.message, refusal.value.data


def _tampered(sealed: str) -> str:
    return sealed[:-4] + ("BBBB" if sealed.endswith("AAAA") else "AAAA")


FORGERIES: dict[str, Callable[[str], object]] = {
    "forged": lambda _: "v1.AAAA",
    "empty": lambda _: "",
    "plaintext": lambda _: PLAINTEXT,
    "tampered": _tampered,
    "other-version": lambda sealed: "v2." + sealed[3:],
    "not-text": lambda _: 7,
}


@pytest.mark.parametrize("forgery", list(FORGERIES))
async def test_a_forged_state_never_reaches_a_handler_and_is_reported(forgery: str) -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    with as_client("kitchen-node"):
        state = FORGERIES[forgery](await rounds.first())
        with pytest.raises(MCPError) as refusal:
            await rounds.retry(state)

    assert wire_error(refusal) == (
        types.INVALID_PARAMS,
        "Invalid or expired requestState",
        {"reason": "invalid_request_state"},
    )
    assert rounds.seen == []
    assert_reported_once(telemetry, StateRejection.SEAL)


async def test_a_state_sealed_under_another_key_is_refused_and_reported() -> None:
    # What a client still holds after a restart without configured keys looks exactly like this.
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    with as_client("kitchen-node"):
        foreign = await Rounds(RecordingTelemetry(), keys=[OTHER_KEY]).first()
        with pytest.raises(MCPError):
            await rounds.retry(foreign)

    assert rounds.seen == []
    assert_reported_once(telemetry, StateRejection.SEAL)


@pytest.mark.parametrize(
    ("client", "tool", "arguments"),
    [
        ("lounge-node", "act", DIM),
        ("kitchen-node", "run_routine", DIM),
        ("kitchen-node", "act", {**DIM, "targets": {"area": "*"}}),
        ("kitchen-node", "act", {**DIM, "idempotency_key": "turn-8"}),
    ],
    ids=["another-client", "another-tool", "wider-arguments", "another-call"],
)
async def test_a_state_swapped_between_clients_tools_or_arguments_is_reported(
    client: str, tool: str, arguments: dict[str, Any]
) -> None:
    # The token is genuine and unsealed fine: only the SDK's claims check refuses it.
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)
    with as_client("kitchen-node"):
        sealed = await rounds.first()

    with as_client(client), pytest.raises(MCPError):
        await rounds.retry(sealed, tool, arguments)

    assert rounds.seen == []
    assert_reported_once(telemetry, StateRejection.SEAL)


async def test_a_state_sealed_by_another_service_with_the_same_keys_is_reported() -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    with as_client("kitchen-node"):
        elsewhere = await Rounds(RecordingTelemetry(), audience="another-service").first()
        with pytest.raises(MCPError):
            await rounds.retry(elsewhere)

    assert rounds.seen == []
    assert_reported_once(telemetry, StateRejection.SEAL)


async def test_a_state_replayed_after_its_seal_ran_out_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_800_000_000.0]
    monkeypatch.setattr(mcp.server.request_state, "time", SimpleNamespace(time=lambda: now[0]))
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    with as_client("kitchen-node"):
        sealed = await rounds.first()
        now[0] += STATE_SEAL_TTL_S - 1
        await rounds.retry(sealed)
        assert telemetry.events == [], "a state inside its 70 seconds is not an event"
        now[0] += 2
        with pytest.raises(MCPError):
            await rounds.retry(sealed)

    assert rounds.seen == [PLAINTEXT]
    assert_reported_once(telemetry, StateRejection.SEAL)


@pytest.mark.parametrize("foreign", ["not json {", "{}", '{"challenge_id":"c","client":"x"}'])
async def test_a_state_a_handler_cannot_read_is_reported_and_answered_like_a_forgery(
    foreign: str,
) -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)
    ran: list[str] = []

    async def handler(ctx: ServerRequestContext) -> HandlerResult:
        assert ctx.params is not None
        read_round(MODERN, ctx.params["requestState"], None)
        ran.append("a use case")
        return types.CallToolResult(content=[])

    with as_client("kitchen-node"):
        sealed = await rounds.first(state=foreign)
        with pytest.raises(MCPError) as unread:
            await rounds.retry(sealed, handler=handler)
        with pytest.raises(MCPError) as forged:
            await Rounds(RecordingTelemetry()).retry("v1.AAAA")

    assert ran == [], "no use case runs on a state this server did not write"
    assert wire_error(unread) == wire_error(forged), "a client cannot tell the two apart"
    assert isinstance(unread.value.__cause__, InvalidConfirmationState)
    assert foreign not in f"{unread.value} {unread.value!r} {unread.value.__cause__!r}"
    assert_reported_once(telemetry, StateRejection.PARSE)


async def test_a_handler_that_answers_the_refusal_itself_is_still_reported_once() -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)
    answer = MCPError(
        types.INVALID_PARAMS, "Invalid or expired requestState", {"reason": "invalid_request_state"}
    )

    async def handler(_: ServerRequestContext) -> HandlerResult:
        raise answer

    with as_client("kitchen-node"):
        sealed = await rounds.first()
        with pytest.raises(MCPError) as refusal:
            await rounds.retry(sealed, handler=handler)

    assert refusal.value is answer
    assert_reported_once(telemetry, StateRejection.PARSE)


@pytest.mark.parametrize(
    "failure",
    [
        MCPError(types.INVALID_PARAMS, "Unknown tool"),
        MCPError(types.INVALID_PARAMS, "Invalid request parameters", ""),
        MCPError(types.INTERNAL_ERROR, "Internal error", {"reason": "invalid_request_state"}),
        RuntimeError("the house fell over"),
        asyncio.CancelledError(),
    ],
    ids=["unknown-tool", "bad-params", "another-code", "crash", "cancelled"],
)
async def test_any_other_failure_passes_through_and_is_not_a_rejected_state(
    failure: BaseException,
) -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    async def handler(_: ServerRequestContext) -> HandlerResult:
        raise failure

    with as_client("kitchen-node"):
        sealed = await rounds.first()
        with pytest.raises(type(failure)) as raised:
            await rounds.retry(sealed, handler=handler)

    assert raised.value is failure
    assert telemetry.events == [] and telemetry.metrics == []


async def test_a_request_that_carries_no_state_passes_straight_through() -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)
    listed = types.ListToolsResult(tools=[])

    async def handler(ctx: ServerRequestContext) -> HandlerResult:
        return listed if ctx.method == "tools/list" else types.CallToolResult(content=[])

    with as_client("kitchen-node"):
        assert await rounds.boundary(call("", {}, method="tools/list"), handler) is listed
        assert await rounds.boundary(call("find", {"query": "blind"}), handler) is not None

    assert telemetry.events == [] and telemetry.metrics == []

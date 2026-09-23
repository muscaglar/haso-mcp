"""The key a state is sealed under, and the report of every confirmation state that is refused.

The boundary under test is the one `state_boundary` builds, around the SDK's real
`RequestStateBoundary`; a middleware is a plain callable, so no server and no socket is needed.
The key: without a configured ring each process seals under its own, so a state from before a
restart opens nothing. The report: `confirmation.state.rejected` is an event worth an alert (a
state was forged, swapped between tools or clients, or replayed after its seal ran out), and the
SDK refuses most of those only AFTER its codec has unsealed the token, so the report is made
around the SDK's boundary. The seal itself (the forged, the swapped, the foreign-audience and
the expired state, and a state per round) is proven through the real server:
tests/mcp_servers/test_confirmation.py.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Generator
from typing import Any, cast

import pytest
from mcp import types
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError

from haso_house.ports import LogEvent, LogLevel, MetricName, StateRejection
from haso_house.testing import RecordingTelemetry
from haso_mcp.confirmation import (
    InvalidConfirmationState,
    read_round,
    state_boundary,
    state_security,
)

MODERN = "2026-07-28"
KEY = "elm-cottage-state-sealing-test-key-0001"
AUDIENCE = "haso-voice"
PLAINTEXT = '{"challenge_id":"challenge-1"}'
DIM = {"action": "turn_on", "targets": {"area": "lounge"}, "idempotency_key": "turn-7"}


def call(state: object = None) -> ServerRequestContext:
    """The context the SDK hands a middleware for one call; `state` is what the client echoed."""
    params: dict[str, Any] = {"name": "act", "arguments": DIM}
    if state is not None:
        params["requestState"] = state
    return ServerRequestContext(
        session=cast("Any", None),
        lifespan_context={},
        protocol_version=MODERN,
        method="tools/call",
        params=params,
    )


@contextlib.contextmanager
def as_client(client_id: str) -> Generator[None]:
    """Run the block as a request the SDK authenticated for this client."""
    user = AuthenticatedUser(AccessToken(token="withheld", client_id=client_id, scopes=[]))
    reset = auth_context_var.set(user)
    try:
        yield
    finally:
        auth_context_var.reset(reset)


class Rounds:
    """A boundary around a handler that asks for confirmation once, then sees the echoed state.

    Attributes:
        boundary: The middleware under test.
        seen: Every state that reached the handler on a retry, as the handler saw it.
    """

    def __init__(self, telemetry: RecordingTelemetry, *, ephemeral: bool = False) -> None:
        ring = None if ephemeral else [KEY]
        self.boundary = state_boundary(telemetry, audience=AUDIENCE, keys=ring)
        self.seen: list[object] = []

    async def first(self, *, state: str = PLAINTEXT) -> str:
        """Make the first call; return the sealed state the client would be sent."""

        async def ask(_: ServerRequestContext) -> HandlerResult:
            return types.InputRequiredResult(request_state=state)

        result = await self.boundary(call(), ask)
        assert isinstance(result, types.InputRequiredResult) and result.request_state is not None
        return result.request_state

    async def retry(self, state: object, *, handler: CallNext | None = None) -> HandlerResult:
        """Retry with an echoed state. The default handler records the state it was given."""

        async def record(ctx: ServerRequestContext) -> HandlerResult:
            assert ctx.params is not None
            self.seen.append(ctx.params["requestState"])
            return types.CallToolResult(content=[])

        return await self.boundary(call(state), handler or record)


def assert_refused(refusal: pytest.ExceptionInfo[MCPError]) -> None:
    assert refusal.value.code == types.INVALID_PARAMS
    assert refusal.value.message == "Invalid or expired requestState"
    assert refusal.value.data == {"reason": "invalid_request_state"}


async def test_without_configured_keys_each_process_seals_under_its_own() -> None:
    one = Rounds(RecordingTelemetry(), ephemeral=True)
    other = Rounds(RecordingTelemetry(), ephemeral=True)

    with as_client("kitchen-node"):
        sealed = await one.first()
        await one.retry(sealed)
        with pytest.raises(MCPError) as refusal:
            await other.retry(sealed)

    assert_refused(refusal)
    assert (one.seen, other.seen) == ([PLAINTEXT], [])


@pytest.mark.parametrize("keys", [[], ["too-short"], [KEY, KEY]], ids=["none", "short", "twice"])
def test_a_key_ring_the_sdk_refuses_fails_at_start_up(keys: list[str]) -> None:
    with pytest.raises(ValueError, match="key"):
        state_security(keys=keys)
    with pytest.raises(ValueError, match="key"):
        state_boundary(RecordingTelemetry(), audience="haso-voice", keys=keys)


def assert_reported_once(telemetry: RecordingTelemetry, cause: StateRejection) -> None:
    """Exactly one warning and one count, holding the cause and nothing a client sent."""
    (event,) = telemetry.events
    assert (event.event, event.level) == (LogEvent.CONFIRMATION_STATE_REJECTED, LogLevel.WARNING)
    assert event.fields == {"cause": cause}
    assert telemetry.total(MetricName.STATE_REJECTIONS, cause=cause) == 1
    assert telemetry.total(MetricName.STATE_REJECTIONS) == 1


def wire_error(refusal: pytest.ExceptionInfo[MCPError]) -> tuple[int, str, object]:
    return refusal.value.code, refusal.value.message, refusal.value.data


async def test_a_state_a_handler_cannot_read_is_reported_and_answered_like_a_forgery() -> None:
    # Which states `read_round` cannot read is test_confirmation_rounds.py; this is one of them.
    foreign = '{"challenge_id":"c","client":"x"}'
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

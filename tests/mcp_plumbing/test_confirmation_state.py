"""The seal on a confirmation state, and the report of every state that is refused.

The boundary under test is the one `state_boundary` builds, around the SDK's real
`RequestStateBoundary`; a middleware is a plain callable, so no server and no socket is needed.
The seal: 70 seconds, bound to the client, under a rotating key ring. The report:
`confirmation.state.rejected` is an event worth an alert (a state was forged, swapped between
tools or clients, or replayed after its seal ran out), and the SDK refuses most of those only
AFTER its codec has unsealed the token, so the report is made around the SDK's boundary. The
swapped, the foreign-audience and the expired state are proven once, through the real server:
tests/mcp_servers/test_confirmation.py.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Generator
from typing import Any, cast

import pytest
from mcp import types
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError

from haso_house.domain import STATE_SEAL_TTL_S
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
OTHER_KEY = "elm-cottage-state-sealing-test-key-0002"
AUDIENCE = "haso-voice"
PLAINTEXT = '{"challenge_id":"challenge-1"}'
DIM = {"action": "turn_on", "targets": {"area": "lounge"}, "idempotency_key": "turn-7"}


def call(
    tool: str, arguments: dict[str, Any], state: object = None, *, method: str = "tools/call"
) -> ServerRequestContext:
    """The context the SDK hands a middleware for one request; `state` is what the client echoed."""
    params: dict[str, Any] = {"name": tool, "arguments": arguments}
    if state is not None:
        params["requestState"] = state
    return ServerRequestContext(
        session=cast("Any", None),
        lifespan_context={},
        protocol_version=MODERN,
        method=method,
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

    def __init__(
        self,
        telemetry: RecordingTelemetry,
        *,
        keys: list[str] | None = None,
        audience: str = AUDIENCE,
        ephemeral: bool = False,
    ) -> None:
        ring = None if ephemeral else ([KEY] if keys is None else keys)
        self.boundary = state_boundary(telemetry, audience=audience, keys=ring)
        self.seen: list[object] = []

    async def first(
        self, tool: str = "act", arguments: dict[str, Any] | None = None, *, state: str = PLAINTEXT
    ) -> str:
        """Make the first call; return the sealed state the client would be sent."""

        async def ask(_: ServerRequestContext) -> HandlerResult:
            return types.InputRequiredResult(request_state=state)

        result = await self.boundary(call(tool, arguments or DIM), ask)
        assert isinstance(result, types.InputRequiredResult) and result.request_state is not None
        return result.request_state

    async def retry(
        self,
        state: object,
        tool: str = "act",
        arguments: dict[str, Any] | None = None,
        *,
        handler: CallNext | None = None,
    ) -> HandlerResult:
        """Retry with an echoed state. The default handler records the state it was given."""

        async def record(ctx: ServerRequestContext) -> HandlerResult:
            assert ctx.params is not None
            self.seen.append(ctx.params["requestState"])
            return types.CallToolResult(content=[])

        return await self.boundary(call(tool, arguments or DIM, state), handler or record)


def assert_refused(refusal: pytest.ExceptionInfo[MCPError]) -> None:
    assert refusal.value.code == types.INVALID_PARAMS
    assert refusal.value.message == "Invalid or expired requestState"
    assert refusal.value.data == {"reason": "invalid_request_state"}


def test_the_seal_lives_seventy_seconds_and_stays_bound_to_the_client() -> None:
    for security in (state_security(keys=[KEY]), state_security()):
        assert security.ttl == STATE_SEAL_TTL_S == 70.0
        assert security.bind_principal is not None
        assert security.audience is None, "the boundary supplies the server's own name"


def test_the_policys_codec_round_trips() -> None:
    codec = state_security(keys=[KEY]).codec

    assert codec.unseal(codec.seal(b"payload")) == b"payload"


async def test_a_state_is_sealed_on_the_way_out_and_read_back_on_the_way_in() -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    with as_client("kitchen-node"):
        sealed = await rounds.first()
        result = await rounds.retry(sealed)

    assert sealed.startswith("v1.") and "challenge" not in sealed
    assert rounds.seen == [PLAINTEXT]
    assert result == types.CallToolResult(content=[])
    assert telemetry.events == [] and telemetry.metrics == []


async def test_every_round_is_sealed_afresh_and_an_older_state_stays_valid() -> None:
    # A witness poll is answered with a fresh state; the client may still hold the older one.
    rounds = Rounds(RecordingTelemetry())

    with as_client("kitchen-node"):
        first, second = await rounds.first(), await rounds.first()
        await rounds.retry(first)
        await rounds.retry(second)

    assert first != second
    assert rounds.seen == [PLAINTEXT, PLAINTEXT]


async def test_a_key_ring_keeps_states_alive_across_a_rotation() -> None:
    with as_client("kitchen-node"):
        sealed_before = await Rounds(RecordingTelemetry(), keys=[KEY]).first()
        after = Rounds(RecordingTelemetry(), keys=[OTHER_KEY, KEY])
        await after.retry(sealed_before)

    assert after.seen == [PLAINTEXT]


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

"""Two rounds of one tool call through the state boundary, with no server and no socket.

Shared by the tests of the seal and of its reporting. The boundary under test is the one
`state_boundary` builds, around the SDK's real `RequestStateBoundary`: that is where the rules
have to hold, and a middleware is a plain callable.
"""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from typing import Any, cast

from mcp import types
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext

from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.confirmation import state_boundary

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
        protocol_version="2026-07-28",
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

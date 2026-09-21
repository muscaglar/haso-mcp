"""Confirmation rounds on the protocol: `PendingConfirmation` out, `ConfirmationRound` back in.

The sealed state holds the challenge id and nothing else; single use and the deadline are the
challenge ledger's to enforce, not the seal's (docs/CONTRACTS.md section 5).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast

from mcp import types
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp.shared.exceptions import MCPError
from mcp.types.version import MODERN_PROTOCOL_VERSIONS

from haso_house.domain import (
    STATE_SEAL_TTL_S,
    ChallengeId,
    ConfirmationKind,
    ConfirmationRound,
    HasoError,
    PendingConfirmation,
    SoftAnswer,
)
from haso_house.ports import LogEvent, MetricName, StateRejection, Telemetry
from haso_mcp.envelope import envelope_meta

CONFIRM_KEY = "confirm"
"""The key of the one input request of a SOFT round, and of the one boolean in its form."""

_STATE_KEY = "challenge_id"
_MAX_STATE_LENGTH = 512
_REFUSAL_MESSAGE = "Invalid or expired requestState"
_REFUSAL_REASON = "invalid_request_state"


class InvalidConfirmationState(HasoError):  # noqa: N818  the name is part of the adapter's contract
    """An echoed state unsealed, but it is not a state this server wrote.

    A handler lets it rise; `ReportingStateBoundary` reports it and answers with a protocol error.
    """


def to_input_required(pending: PendingConfirmation) -> types.InputRequiredResult:
    """Turn a use case's "not yet" into the round the client sees.

    The form's message is the envelope's `say`: a client speaks one of them, never both.
    """
    requests: dict[str, types.InputRequest] | None = None
    if pending.challenge.binding.kind is ConfirmationKind.SOFT:
        prompt = pending.envelope.say or pending.challenge.prompt
        form = types.ElicitRequestFormParams(message=prompt, requested_schema=_yes_or_no())
        requests = {CONFIRM_KEY: types.ElicitRequest(params=form)}
    state = json.dumps({_STATE_KEY: pending.challenge.challenge_id}, separators=(",", ":"))
    return types.InputRequiredResult(
        input_requests=requests, request_state=state, _meta=envelope_meta(pending.envelope)
    )


def read_round(
    protocol_version: str | None,
    request_state: str | None,
    input_responses: Mapping[str, object] | None,
) -> ConfirmationRound:
    """Read where a call stands in the confirmation protocol.

    `request_state` is already unsealed (None on a first call); an old protocol version gets
    `supported=False`. Raises `InvalidConfirmationState` for a state this server did not write.
    """
    if protocol_version not in MODERN_PROTOCOL_VERSIONS:
        return ConfirmationRound(supported=False)
    if request_state is None:
        return ConfirmationRound()
    challenge_id = _challenge_id_of(request_state)
    if challenge_id is None:
        raise InvalidConfirmationState("the confirmation state was not written by this server")
    return ConfirmationRound(challenge_id=challenge_id, answer=_answer_of(input_responses))


def state_security(*, keys: Sequence[str] | None = None) -> RequestStateSecurity:
    """Build the sealing policy of confirmation states, which live `STATE_SEAL_TTL_S` seconds.

    `keys` is the key ring, each at least 32 bytes (the first seals, all unseal); None makes a
    key for this process. Raises `ValueError` when the SDK refuses the ring.
    """
    if keys is None:
        return RequestStateSecurity.ephemeral(ttl=STATE_SEAL_TTL_S)
    return RequestStateSecurity(keys=list(keys), ttl=STATE_SEAL_TTL_S)


def state_boundary(
    telemetry: Telemetry, *, audience: str, keys: Sequence[str] | None = None
) -> ReportingStateBoundary:
    """Build the middleware a server appends so that states are sealed and refusals reported.

    `audience` is the server's own name: a state sealed for another service is refused. Raises
    `ValueError` when the SDK refuses the key ring.
    """
    sealing = RequestStateBoundary(state_security(keys=keys), default_audience=audience)
    return ReportingStateBoundary(sealing, telemetry)


class ReportingStateBoundary:
    """The SDK's request-state boundary, with every refused confirmation state reported.

    Cause `seal` is a state the SDK refused, `parse` one a handler refused; both get the same
    answer on the wire, and the report holds nothing a client sent.
    """

    def __init__(self, sealing: RequestStateBoundary, telemetry: Telemetry) -> None:
        self._sealing = sealing
        self._telemetry = telemetry

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        """Run the request through the seal; report a refused state, then let the refusal rise."""
        unsealed = False

        async def past_the_seal(inner: ServerRequestContext[Any, Any]) -> HandlerResult:
            nonlocal unsealed
            unsealed = True
            return await call_next(inner)

        try:
            return await self._sealing(ctx, past_the_seal)
        except InvalidConfirmationState as foreign:
            self._report(StateRejection.PARSE)
            reason = {"reason": _REFUSAL_REASON}
            raise MCPError(types.INVALID_PARAMS, _REFUSAL_MESSAGE, reason) from foreign
        except MCPError as refusal:
            if _refuses_a_state(refusal):
                self._report(StateRejection.PARSE if unsealed else StateRejection.SEAL)
            raise

    def _report(self, cause: StateRejection) -> None:
        self._telemetry.event(LogEvent.CONFIRMATION_STATE_REJECTED, cause=cause)
        self._telemetry.count(MetricName.STATE_REJECTIONS, cause=cause)


def _refuses_a_state(error: MCPError) -> bool:
    """Whether this is the protocol's refusal of a `requestState`, and of nothing else."""
    return error.code == types.INVALID_PARAMS and error.data == {"reason": _REFUSAL_REASON}


def _yes_or_no() -> dict[str, object]:
    """The form of a SOFT round: one required boolean. Built afresh, so no result shares it."""
    return {
        "type": "object",
        "properties": {CONFIRM_KEY: {"type": "boolean"}},
        "required": [CONFIRM_KEY],
    }


def _challenge_id_of(state: str) -> ChallengeId | None:
    """Return the challenge id a state holds, or None when this module did not write it."""
    if len(state) > _MAX_STATE_LENGTH:
        return None
    try:
        content: object = json.loads(state)
    except ValueError:
        return None
    if not isinstance(content, dict):
        return None
    fields = cast("dict[str, object]", content)
    challenge_id = fields.get(_STATE_KEY)
    if len(fields) != 1 or not isinstance(challenge_id, str) or not challenge_id:
        return None
    return ChallengeId(challenge_id)


def _answer_of(responses: Mapping[str, object] | None) -> SoftAnswer | None:
    """Read the answer to the SOFT form: a yes needs `accept` and `confirm: true`, exactly.

    No response under the form's key is no answer; anything malformed is a decline.
    """
    if responses is None or CONFIRM_KEY not in responses:
        return None
    response = responses[CONFIRM_KEY]
    if isinstance(response, types.ElicitResult):
        action, content = response.action, response.content
    elif isinstance(response, Mapping):
        fields = cast("Mapping[str, object]", response)
        action, content = fields.get("action"), fields.get("content")
    else:
        return SoftAnswer.DECLINED
    if action != "accept" or not isinstance(content, Mapping):
        return SoftAnswer.DECLINED
    confirmed = cast("Mapping[str, object]", content).get(CONFIRM_KEY) is True
    return SoftAnswer.ACCEPTED if confirmed else SoftAnswer.DECLINED

"""Confirmation rounds on the protocol: `PendingConfirmation` out, `ConfirmationRound` back in.

A use case answers "not yet" with a `PendingConfirmation`. On the wire that is the protocol's
input-required result (docs/CONTRACTS.md section 5): a SOFT round carries one yes/no form, a
WITNESS round carries state only, and both carry the envelope in the result `_meta`. The client
retries the same call and echoes the state; `read_round` turns what it echoed into the
`ConfirmationRound` the use case is given.

The state this module writes holds the challenge id and nothing else. The SDK's boundary seals
it to the client, the tool and the arguments, here for 70 seconds. Neither the seal nor this
module enforces single use or the deadline: the challenge ledger is the only authority, and it
treats the id as untrusted.

Every state refused before a use case runs is logged and counted as
`confirmation.state.rejected`, in ONE place: the `ReportingStateBoundary` a server installs with
`state_boundary`. It stands around the SDK's boundary and not inside its codec, because the SDK
refuses most states AFTER the codec has unsealed them (the seal's age, the tool, the arguments,
the client, the audience), where a codec never sees the refusal. The report is a log event and a
counter; an audit record for it is deferred (docs/ARCHITECTURE.md section 11).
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

from haso_house.domain.challenges import STATE_SEAL_TTL_S, ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound, PendingConfirmation, SoftAnswer
from haso_house.domain.errors import HasoError
from haso_house.domain.ids import ChallengeId
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import StateRejection
from haso_house.ports.telemetry_metrics import MetricName
from haso_mcp.envelope import envelope_meta

CONFIRM_KEY = "confirm"
"""The key of the one input request of a SOFT round, and of the one boolean in its form."""

_STATE_KEY = "challenge_id"
_MAX_STATE_LENGTH = 512
_REFUSAL_MESSAGE = "Invalid or expired requestState"
_REFUSAL_REASON = "invalid_request_state"


class InvalidConfirmationState(HasoError):  # noqa: N818  the name is part of the adapter's contract
    """An echoed state unsealed, but it is not a state this server wrote.

    A handler lets it rise: the `ReportingStateBoundary` reports it and answers exactly like a
    state the seal refused, a protocol error, so no use case runs.
    """


def to_input_required(pending: PendingConfirmation) -> types.InputRequiredResult:
    """Turn a use case's "not yet" into the round the client sees.

    Only the challenge id goes into the state. The form's message is the envelope's `say`, so
    that both carry the same server-authored sentence (a client speaks one of them, never both).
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

    Args:
        protocol_version: The version the request was made under. Only the modern era can carry
            a second round; anything else, None included, is answered `supported=False`.
        request_state: The echoed state, ALREADY unsealed by the boundary; None on a first call.
        input_responses: The client's answers by input-request key, as models or as JSON.

    Raises:
        InvalidConfirmationState: The state is not one `to_input_required` wrote. Its text never
            quotes the state. Let it rise out of the handler: the boundary reports it with
            cause `parse` and answers the client.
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
    """Build the policy confirmation states are sealed with: 70 seconds, bound to the client.

    The seal lives `STATE_SEAL_TTL_S` (one deadline plus one long-poll), not the SDK's ten
    minutes. The policy alone reports nothing: a server installs `state_boundary`, which seals
    with this policy AND reports every state it refuses.

    Args:
        keys: The sealing key ring, each at least 32 bytes; the first seals, all unseal. None
            means a key made for this process: a restart then invalidates pending rounds, which
            the 70-second life makes harmless.

    Raises:
        ValueError: The SDK refused the key ring (empty, a short key, a duplicate).
    """
    if keys is None:
        return RequestStateSecurity.ephemeral(ttl=STATE_SEAL_TTL_S)
    return RequestStateSecurity(keys=list(keys), ttl=STATE_SEAL_TTL_S)


def state_boundary(
    telemetry: Telemetry, *, audience: str, keys: Sequence[str] | None = None
) -> ReportingStateBoundary:
    """Build the middleware a server appends so that states are sealed and refusals reported.

    Args:
        telemetry: Where refused states are reported.
        audience: The server's own name. A state sealed by another service that shares the keys
            is refused.
        keys: The sealing key ring, as `state_security` takes it.

    Raises:
        ValueError: The SDK refused the key ring.
    """
    sealing = RequestStateBoundary(state_security(keys=keys), default_audience=audience)
    return ReportingStateBoundary(sealing, telemetry)


class ReportingStateBoundary:
    """The SDK's request-state boundary, with every refused confirmation state reported.

    It is a server middleware. A state the SDK refuses never reaches a handler: that is cause
    `seal` (forged, altered, under another key, too old, or sealed for another client, tool,
    arguments or service). A state that unsealed but that a handler refused with
    `InvalidConfirmationState` is cause `parse`, and is answered with the SDK's own refusal, so
    the two cannot be told apart on the wire. The report holds the cause and nothing a client
    sent. Anything else that rises passes through untouched, and nothing is awaited but the rest
    of the chain.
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
    """Read the answer to the SOFT form: a yes needs `accept` AND `confirm: true`, exactly.

    No response under the form's key is no answer at all (a witness poll never has one). Any
    other response, however malformed, is a decline: a confirmation is never inferred.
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

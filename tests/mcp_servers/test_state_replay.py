"""A confirmation state works for ONE client, ONE tool and ONE set of arguments, and no other.

The seal is the SDK's and its reporting is mcp-plumbing's. What is this package's is that the
boundary is INSTALLED on the voice server (the low-level server brings none), with the server's
name as audience, and INSIDE the middleware that binds who is calling: a rejected state is worth
an alert, and an alert that does not name its sender cannot be acted on. Take
`server.middleware.append(...)` out of `build_voice_server` and every test here goes red: the
handler would then be handed whatever a client sent.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client, types
from mcp.shared.exceptions import MCPError

from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound
from haso_house.domain.entry_points import Mount
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import ChallengeId
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import StateRejection
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.confirmation import ReportingStateBoundary, state_boundary
from haso_mcp.voice_server import SERVER_NAME
from tests.mcp_servers.harness import LIGHT_ON, STATE_KEY, Mounts, as_client, request_context
from tests.mcp_servers.stubs import pending

REFUSAL = (-32602, "Invalid or expired requestState", {"reason": "invalid_request_state"})


async def _pending_state(client: Client, mounts: Mounts) -> str:
    mounts.script.replies["act"] = pending(ConfirmationKind.WITNESS)
    first = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)
    assert isinstance(first, types.InputRequiredResult) and first.request_state is not None
    return first.request_state


async def _refused(client: Client, tool: str, arguments: dict[str, Any], state: str) -> None:
    with pytest.raises(MCPError) as refusal:
        await client.session.call_tool(
            tool, arguments, request_state=state, allow_input_required=True
        )
    assert (refusal.value.code, refusal.value.message, refusal.value.data) == REFUSAL


def _assert_stopped_at_the_seal(
    mounts: Mounts, cause: StateRejection, sender: str = "kitchen-node"
) -> None:
    assert len(mounts.script.asked) == 1, "only the first call reached a use case"
    assert len(mounts.guard.admitted) == 0, "and this module admitted nothing"
    (event,) = mounts.telemetry.events_named(LogEvent.CONFIRMATION_STATE_REJECTED)
    assert event.fields == {"cause": cause}
    assert event.context == {"client_id": sender, "client_kind": "voice"}
    assert mounts.telemetry.total(MetricName.STATE_REJECTIONS, cause=cause) == 1


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("act", {**LIGHT_ON, "targets": {"area": "*"}}),
        ("act", {**LIGHT_ON, "idempotency_key": "turn-8"}),
        ("run_routine", {"routine": "goodnight", "idempotency_key": "turn-7"}),
        ("find", {}),
    ],
    ids=["wider-arguments", "another-call", "another-tool", "a-read-tool"],
)
async def test_a_state_replayed_with_other_arguments_or_on_another_tool_is_rejected(
    tool: str, arguments: dict[str, Any]
) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        state = await _pending_state(client, mounts)
        await _refused(client, tool, arguments, state)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL)


async def test_a_state_replayed_by_another_client_is_rejected() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as kitchen:
        state = await _pending_state(kitchen, mounts)
    async with mounts.connect(Mount.VOICE, LOUNGE_NODE_KEY) as lounge:
        await _refused(lounge, "act", LIGHT_ON, state)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL, sender="lounge-node")


@pytest.mark.parametrize("forged", ["v1.AAAA", "", '{"challenge_id":"challenge-1"}'])
async def test_a_state_this_server_did_not_seal_never_reaches_a_use_case(forged: str) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await _pending_state(client, mounts)
        await _refused(client, "act", LIGHT_ON, forged)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL)


async def test_a_state_sealed_for_another_service_with_the_same_keys_is_rejected() -> None:
    mounts = Mounts()
    elsewhere = state_boundary(RecordingTelemetry(), audience="haso-operator", keys=[STATE_KEY])
    foreign = await _sealed_by(elsewhere, '{"challenge_id":"challenge-1"}')

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await _pending_state(client, mounts)
        await _refused(client, "act", LIGHT_ON, foreign)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL)


async def test_a_sealed_state_this_server_did_not_write_rises_to_the_boundary() -> None:
    # The seal is genuine (same keys, same audience, same client, tool and arguments), but the
    # content is not a challenge id. The handler lets the refusal rise; no use case runs.
    mounts = Mounts()
    twin = state_boundary(RecordingTelemetry(), audience=SERVER_NAME, keys=[STATE_KEY])
    unreadable = await _sealed_by(twin, "not what this server writes")

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await _pending_state(client, mounts)
        await _refused(client, "act", LIGHT_ON, unreadable)

    _assert_stopped_at_the_seal(mounts, StateRejection.PARSE)


async def test_a_state_replayed_after_success_reaches_the_use_case_and_the_ledger_answers() -> None:
    # The seal does not enforce single use; the challenge ledger does. So the replay must get
    # THROUGH to the use case, which asks the ledger (here: a stub that knows the id is gone).
    gone = ToolEnvelope.because(ReasonCode.CHALLENGE_UNKNOWN)
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        state = await _pending_state(client, mounts)
        mounts.script.replies["act"] = ToolEnvelope.ok()
        done = await client.session.call_tool("act", LIGHT_ON, request_state=state)
        mounts.script.replies["act"] = gone
        replayed = await client.session.call_tool("act", LIGHT_ON, request_state=state)

    assert done.structured_content == ToolEnvelope.ok().to_wire()
    assert replayed.is_error is False
    assert replayed.structured_content == gone.to_wire()
    retry = ConfirmationRound(challenge_id=ChallengeId("challenge-1"))
    assert [asked.confirmation for asked in mounts.script.asked] == [
        ConfirmationRound(),
        retry,
        retry,
    ]
    assert mounts.telemetry.events_named(LogEvent.CONFIRMATION_STATE_REJECTED) == []


async def _sealed_by(boundary: ReportingStateBoundary, plaintext: str) -> str:
    """Seal `plaintext` as the kitchen node's first `act` round, with a boundary of our making."""

    async def ask(_: object) -> types.InputRequiredResult:
        return types.InputRequiredResult(request_state=plaintext)

    with as_client("kitchen-node"):
        params = {"name": "act", "arguments": LIGHT_ON}
        result = await boundary(request_context("tools/call", params), ask)
    assert isinstance(result, types.InputRequiredResult) and result.request_state is not None
    return result.request_state

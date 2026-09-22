"""Confirmation on the voice mount: the round a client is sent, its retry, and replayed states.

A use case's "not yet" becomes a confirmation round, and the client's retry comes back as one. A
state works for ONE client, ONE tool and ONE set of arguments, for 70 seconds; single use is the
ledger's job, not the seal's. Two of these tests are the package's SDK spikes (the round's wire
JSON with its `_meta`, and the 70-second seal): if one goes red after an SDK upgrade, read
docs/CONTRACTS.md section 11 first. The other two spikes are the 403 test of
test_authentication.py and the context-document test of test_resources.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import mcp.server.request_state
import pytest
from mcp import Client, types
from mcp.shared.exceptions import MCPError

from haso_house.domain import (
    ENVELOPE_META_KEY,
    STATE_SEAL_TTL_S,
    ChallengeId,
    ConfirmationKind,
    ConfirmationRound,
    EntryPoint,
    Mount,
    ReasonCode,
    SoftAnswer,
    ToolEnvelope,
)
from haso_house.ports import LogEvent, LogLevel, MetricName, SpanName, StateRejection
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    FakeClock,
    RecordingCallGuard,
    RecordingTelemetry,
    SequentialIdSource,
    StaticClientDirectory,
    elm_clients,
)
from haso_mcp.confirmation import ReportingStateBoundary, state_boundary
from haso_mcp.voice_server import SERVER_NAME, BusOutboxCue, VoiceServices, build_voice_server
from tests.mcp_servers.harness import (
    LIGHT_ON,
    STATE_KEY,
    VALID,
    Mounts,
    as_client,
    post,
    request_context,
    turn_meta,
)
from tests.mcp_servers.stubs import (
    PROMPT,
    Script,
    StubControl,
    StubFastPath,
    StubNode,
    StubReads,
    pending,
)

YES = types.ElicitResult(action="accept", content={"confirm": True})
NO = types.ElicitResult(action="decline")


async def _first_round(
    client: Client, mounts: Mounts, kind: ConfirmationKind = ConfirmationKind.WITNESS
) -> str:
    """Make the first call of a confirmed action and return the sealed state it answers."""
    mounts.script.replies["act"] = pending(kind)
    first = await client.session.call_tool(
        "act", LIGHT_ON, meta=turn_meta(), allow_input_required=True
    )
    assert isinstance(first, types.InputRequiredResult) and first.request_state is not None
    return first.request_state


@pytest.mark.parametrize("kind", list(ConfirmationKind))
async def test_a_pending_confirmation_becomes_a_round_and_is_logged(
    kind: ConfirmationKind,
) -> None:
    mounts = Mounts()
    mounts.script.replies["act"] = pending(kind)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        round_ = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)

    assert isinstance(round_, types.InputRequiredResult)
    assert round_.meta is not None
    assert round_.meta[ENVELOPE_META_KEY] == pending(kind).envelope.to_wire()
    assert (round_.input_requests is not None) is (kind is ConfirmationKind.SOFT)
    (event,) = mounts.telemetry.events_named(LogEvent.CONFIRMATION_REQUESTED)
    assert (event.level, event.fields) == (LogLevel.INFO, {"kind": kind})
    assert event.context["tool"] == "act"
    (span,) = mounts.telemetry.spans_named(SpanName.TOOL_CALL)
    assert span.attributes == {
        "status": pending(kind).envelope.status,
        "reason": pending(kind).envelope.reason,
    }


async def test_the_state_a_client_holds_is_sealed_and_shows_no_challenge_id() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        state = await _first_round(client, mounts, ConfirmationKind.WITNESS)

    assert state.startswith("v1.")
    assert "challenge-1" not in state


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (YES, SoftAnswer.ACCEPTED),
        (NO, SoftAnswer.DECLINED),
        (None, None),
        # A confirmation is never inferred: what a sloppy client sends for "yes" declines.
        (types.ElicitResult(action="accept", content={"confirm": "true"}), SoftAnswer.DECLINED),
        (types.ElicitResult(action="accept", content={"confirm": 1}), SoftAnswer.DECLINED),
    ],
    ids=["yes", "no", "no-answer-yet", "a-yes-as-text", "a-yes-as-a-number"],
)
async def test_a_retry_reaches_the_use_case_as_the_round_it_continues(
    answer: types.ElicitResult | None, expected: SoftAnswer | None
) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        state = await _first_round(client, mounts, ConfirmationKind.SOFT)
        mounts.script.replies["act"] = ToolEnvelope.ok()
        final = await client.session.call_tool(
            "act",
            LIGHT_ON,
            meta=turn_meta(),
            request_state=state,
            input_responses=None if answer is None else {"confirm": answer},
        )

    first, retry = mounts.script.asked
    assert first.confirmation == ConfirmationRound()
    assert retry.confirmation == ConfirmationRound(
        challenge_id=ChallengeId("challenge-1"), answer=expected
    )
    assert retry.request == first.request
    assert final.structured_content == ToolEnvelope.ok().to_wire()


async def test_every_poll_of_a_witness_round_reaches_the_use_case_until_it_is_confirmed() -> None:
    # What runs on EVERY witness action: the node polls with the newest state while somebody
    # walks to the button, and a slow node may poll once more with a state it was sent earlier.
    mounts = Mounts()

    async def poll(client: Client, state: str) -> types.InputRequiredResult:
        polled = await client.session.call_tool(
            "act", LIGHT_ON, meta=turn_meta(), request_state=state, allow_input_required=True
        )
        assert isinstance(polled, types.InputRequiredResult) and polled.request_state is not None
        return polled

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        states = [await _first_round(client, mounts)]
        for _ in range(2):
            states.append((await poll(client, states[-1])).request_state or "")
        late = await poll(client, states[0])
        mounts.script.replies["act"] = ToolEnvelope.ok(say="Opening the lounge blind.")
        final = await client.session.call_tool(
            "act", LIGHT_ON, meta=turn_meta(), request_state=states[-1]
        )

    assert final.structured_content == ToolEnvelope.ok(say="Opening the lounge blind.").to_wire()
    assert len({*states, late.request_state}) == 4, "every round is sealed afresh"
    assert late.meta is not None
    assert late.meta[ENVELOPE_META_KEY] == pending(ConfirmationKind.WITNESS).envelope.to_wire()
    first, *polls = mounts.script.asked
    waiting = ConfirmationRound(challenge_id=ChallengeId("challenge-1"), answer=None)
    assert first.confirmation == ConfirmationRound()
    assert [asked.confirmation for asked in polls] == [waiting] * 4
    assert all(asked.request == first.request for asked in polls)
    assert all(asked.ctx.claims == first.ctx.claims for asked in polls), "each poll is in the turn"
    assert mounts.telemetry.events_named(LogEvent.CONFIRMATION_STATE_REJECTED) == []
    assert mounts.guard.admitted == [], "this module charges no poll: admission is the use case's"
    requested = mounts.telemetry.events_named(LogEvent.CONFIRMATION_REQUESTED)
    assert len(requested) == 4, "one line per round SENT (at most one per ten-second long-poll)"


@pytest.mark.parametrize(
    "tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE, EntryPoint.HANDLE_UTTERANCE]
)
async def test_a_client_of_the_handshake_era_is_told_to_the_use_case_as_unable_to_confirm(
    tool: EntryPoint,
) -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY, legacy=True) as client:
        assert client.protocol_version != "2026-07-28"
        result = await client.call_tool(tool.value, VALID[tool])

    assert mounts.script.only.confirmation == ConfirmationRound(supported=False)
    assert result.structured_content == ToolEnvelope.ok().to_wire()


async def test_a_round_nobody_could_answer_is_never_sent() -> None:
    # The port says a use case refuses `confirmation_unsupported` instead. One that mints a
    # challenge anyway has a bug; a legacy wire cannot carry the round, so nothing is sent.
    mounts = Mounts()
    mounts.script.replies["act"] = pending(ConfirmationKind.SOFT)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY, legacy=True) as client:
        result = await client.call_tool("act", LIGHT_ON)

    assert result.is_error is True
    (event,) = mounts.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
    assert event.fields["error_type"] == "UnanswerableConfirmationError"
    assert mounts.telemetry.events_named(LogEvent.CONFIRMATION_REQUESTED) == []


SDK_META_PREFIX = "io.modelcontextprotocol/"
SOFT_FORM = {
    "method": "elicitation/create",
    "params": {
        "mode": "form",
        "message": PROMPT,
        "requestedSchema": {
            "type": "object",
            "properties": {"confirm": {"type": "boolean"}},
            "required": ["confirm"],
        },
    },
}
"""The one input request of a SOFT round, under the key `confirm`."""

REASON_OF = {
    ConfirmationKind.SOFT: "soft_confirmation_required",
    ConfirmationKind.WITNESS: "witness_required",
}


@pytest.mark.parametrize("kind", list(ConfirmationKind))
async def test_spike_2_a_round_is_the_documented_json_and_its_result_meta_survives(
    kind: ConfirmationKind,
) -> None:
    mounts = Mounts()
    mounts.script.replies["act"] = pending(kind)

    async with mounts.http(Mount.VOICE, KITCHEN_NODE_KEY) as http:
        response = await post(
            http, "tools/call", {"name": "act", "arguments": LIGHT_ON, "_meta": turn_meta()}
        )

    # docs/CONTRACTS.md section 5, to the letter. The SDK stamps `_meta` keys of its own.
    result = response.json()["result"]
    ours = {k: v for k, v in result["_meta"].items() if not k.startswith(SDK_META_PREFIX)}
    expected: dict[str, object] = {
        "resultType": "input_required",
        "_meta": {
            ENVELOPE_META_KEY: {
                "contract": 1,
                "status": "needs_confirmation",
                "say": PROMPT,
                "detail": {"kind": kind.value, "expires_in_s": 45},
                "reason": REASON_OF[kind],
            }
        },
    }
    if kind is ConfirmationKind.SOFT:
        expected["inputRequests"] = {"confirm": SOFT_FORM}
    assert response.status_code == 200
    assert result.pop("requestState").startswith("v1.")
    assert {**result, "_meta": ours} == expected


async def test_spike_4_a_state_older_than_70_seconds_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_800_000_000.0]
    monkeypatch.setattr(mcp.server.request_state, "time", SimpleNamespace(time=lambda: now[0]))
    mounts = Mounts()
    mounts.script.replies["act"] = pending(ConfirmationKind.WITNESS)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        first = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)
        assert isinstance(first, types.InputRequiredResult)
        now[0] += STATE_SEAL_TTL_S - 1
        await client.session.call_tool(
            "act", LIGHT_ON, request_state=first.request_state, allow_input_required=True
        )
        now[0] += 2
        with pytest.raises(MCPError) as refusal:
            await client.session.call_tool(
                "act", LIGHT_ON, request_state=first.request_state, allow_input_required=True
            )

    assert (refusal.value.code, refusal.value.message) == (
        types.INVALID_PARAMS,
        "Invalid or expired requestState",
    )
    assert len(mounts.script.asked) == 2, "accepted at 69 seconds; the stale state reached nobody"
    (event,) = mounts.telemetry.events_named(LogEvent.CONFIRMATION_STATE_REJECTED)
    assert event.fields == {"cause": StateRejection.SEAL}
    assert mounts.telemetry.total(MetricName.STATE_REJECTIONS, cause=StateRejection.SEAL) == 1


REFUSAL = (-32602, "Invalid or expired requestState", {"reason": "invalid_request_state"})


async def _refused(client: Client, tool: str, arguments: dict[str, Any], state: str) -> None:
    with pytest.raises(MCPError) as refusal:
        await client.session.call_tool(
            tool, arguments, request_state=state, allow_input_required=True
        )
    assert (refusal.value.code, refusal.value.message, refusal.value.data) == REFUSAL


def _assert_stopped_at_the_seal(
    mounts: Mounts, cause: StateRejection, sender: str = "kitchen-node", tool: str = "act"
) -> None:
    assert len(mounts.script.asked) == 1, "only the first call reached a use case"
    assert len(mounts.guard.admitted) == 0, "and this module admitted nothing"
    (event,) = mounts.telemetry.events_named(LogEvent.CONFIRMATION_STATE_REJECTED)
    assert event.fields == {"cause": cause}
    assert event.context == {"client_id": sender, "client_kind": "voice", "tool": tool}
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
        state = await _first_round(client, mounts)
        await _refused(client, tool, arguments, state)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL, tool=tool)


async def test_a_state_replayed_by_another_client_is_rejected() -> None:
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as kitchen:
        state = await _first_round(kitchen, mounts)
    async with mounts.connect(Mount.VOICE, LOUNGE_NODE_KEY) as lounge:
        await _refused(lounge, "act", LIGHT_ON, state)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL, sender="lounge-node")


async def test_a_state_this_server_did_not_seal_never_reaches_a_use_case() -> None:
    # Exactly what this server writes, unsealed: accepted only by a server without the boundary.
    forged = '{"challenge_id":"challenge-1"}'
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await _first_round(client, mounts)
        await _refused(client, "act", LIGHT_ON, forged)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL)


async def test_a_state_sealed_for_another_service_with_the_same_keys_is_rejected() -> None:
    mounts = Mounts()
    elsewhere = state_boundary(RecordingTelemetry(), audience="haso-operator", keys=[STATE_KEY])
    foreign = await _sealed_by(elsewhere, '{"challenge_id":"challenge-1"}')

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await _first_round(client, mounts)
        await _refused(client, "act", LIGHT_ON, foreign)

    _assert_stopped_at_the_seal(mounts, StateRejection.SEAL)


async def test_a_sealed_state_this_server_did_not_write_rises_to_the_boundary() -> None:
    # The seal is genuine (same keys, same audience, same client, tool and arguments), but the
    # content is not a challenge id. The handler lets the refusal rise; no use case runs.
    mounts = Mounts()
    twin = state_boundary(RecordingTelemetry(), audience=SERVER_NAME, keys=[STATE_KEY])
    unreadable = await _sealed_by(twin, "not what this server writes")

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        await _first_round(client, mounts)
        await _refused(client, "act", LIGHT_ON, unreadable)

    _assert_stopped_at_the_seal(mounts, StateRejection.PARSE)


async def test_a_state_replayed_after_success_reaches_the_use_case_and_the_ledger_answers() -> None:
    # The seal does not enforce single use; the challenge ledger does. So the replay must get
    # THROUGH to the use case, which asks the ledger (here: a stub that knows the id is gone).
    gone = ToolEnvelope.because(ReasonCode.CHALLENGE_UNKNOWN)
    mounts = Mounts()

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        state = await _first_round(client, mounts)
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


async def test_without_a_key_ring_states_are_sealed_with_a_key_made_for_this_process() -> None:
    # What a server started without `state_keys` does: a round still works, within the process.
    script = Script()
    services = VoiceServices(
        control=StubControl(script),
        fast_path=StubFastPath(script),
        reads=StubReads(script),
        node=StubNode(script),
        guard=RecordingCallGuard(),
        clients=StaticClientDirectory(elm_clients(), FakeClock()),
    )
    server = build_voice_server(
        services, FakeClock(), SequentialIdSource(), RecordingTelemetry(), cue=BusOutboxCue()
    )
    script.replies["act"] = pending(ConfirmationKind.SOFT)

    async with Client(server) as client:
        with as_client("kitchen-node"):
            first = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)
            assert isinstance(first, types.InputRequiredResult)
            script.replies["act"] = ToolEnvelope.ok()
            final = await client.session.call_tool(
                "act", LIGHT_ON, request_state=first.request_state
            )

    assert final.structured_content == ToolEnvelope.ok().to_wire()
    assert [asked.confirmation for asked in script.asked] == [
        ConfirmationRound(),
        ConfirmationRound(challenge_id=ChallengeId("challenge-1")),
    ]


async def _sealed_by(boundary: ReportingStateBoundary, plaintext: str) -> str:
    """Seal `plaintext` as the kitchen node's first `act` round, with a boundary of our making."""

    async def ask(_: object) -> types.InputRequiredResult:
        return types.InputRequiredResult(request_state=plaintext)

    with as_client("kitchen-node"):
        params = {"name": "act", "arguments": LIGHT_ON}
        result = await boundary(request_context("tools/call", params), ask)
    assert isinstance(result, types.InputRequiredResult) and result.request_state is not None
    return result.request_state

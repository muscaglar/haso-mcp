"""A use case's "not yet" becomes a confirmation round, and the client's retry comes back as one.

The shape of a round is mcp-plumbing's subject. This package's is the wiring: the round is sent,
sealed, logged, and what the client echoes reaches the use case as a `ConfirmationRound`.
"""

from __future__ import annotations

import pytest
from mcp import Client, types

from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound, SoftAnswer
from haso_house.domain.entry_points import EntryPoint, Mount
from haso_house.domain.envelope import ENVELOPE_META_KEY, ToolEnvelope
from haso_house.domain.ids import ChallengeId
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY
from tests.mcp_servers.harness import LIGHT_ON, VALID, Mounts, turn_meta
from tests.mcp_servers.stubs import PROMPT, pending

YES = types.ElicitResult(action="accept", content={"confirm": True})
NO = types.ElicitResult(action="decline")


async def _first_round(client: Client, mounts: Mounts, kind: ConfirmationKind) -> str:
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


async def test_a_soft_round_asks_the_question_the_envelope_speaks() -> None:
    mounts = Mounts()
    mounts.script.replies["act"] = pending(ConfirmationKind.SOFT)

    async with mounts.connect(Mount.VOICE, KITCHEN_NODE_KEY) as client:
        round_ = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)

    assert isinstance(round_, types.InputRequiredResult) and round_.input_requests is not None
    question = round_.input_requests["confirm"]
    assert isinstance(question, types.ElicitRequest)
    assert question.params.message == PROMPT


@pytest.mark.parametrize(
    ("answer", "expected"),
    [(YES, SoftAnswer.ACCEPTED), (NO, SoftAnswer.DECLINED), (None, None)],
    ids=["yes", "no", "no-answer-yet"],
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
    assert event.fields == {"error_type": "UnanswerableConfirmationError"}
    assert mounts.telemetry.events_named(LogEvent.CONFIRMATION_REQUESTED) == []

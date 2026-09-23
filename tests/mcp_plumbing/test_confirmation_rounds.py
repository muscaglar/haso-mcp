"""Confirmation rounds: the words of the form a client is sent, and how its answer is read.

The JSON of a round, the state a retry carries and the states the seal refuses go through the
real server: tests/mcp_servers/test_confirmation.py. What the reader of this module refuses
once a state is unsealed is here.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from mcp import types

from haso_house.domain import (
    ArgsDigest,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    ClientId,
    ConfirmationKind,
    ConfirmationRound,
    EntryPoint,
    PendingConfirmation,
    PolicyHash,
    ReasonCode,
    SoftAnswer,
    ToolEnvelope,
)
from haso_house.testing import ELM_EPOCH, Elm
from haso_mcp.confirmation import (
    CONFIRM_KEY,
    InvalidConfirmationState,
    read_round,
    to_input_required,
)

MODERN = "2026-07-28"
PROMPT = "Open the lounge blind?"
STATE = json.dumps({"challenge_id": "challenge-1"})
YES = {"confirm": {"action": "accept", "content": {"confirm": True}}}


def _pending(kind: ConfirmationKind) -> PendingConfirmation:
    binding = ChallengeBinding(
        ClientId("kitchen-node"),
        EntryPoint.ACT,
        ArgsDigest("digest-1"),
        kind,
        (Elm.lounge_blind,),
        PolicyHash("hash-1"),
    )
    deadline = ELM_EPOCH + timedelta(seconds=45)
    challenge = Challenge(ChallengeId("challenge-1"), binding, ELM_EPOCH, deadline, PROMPT)
    return PendingConfirmation.of(challenge, ELM_EPOCH)


def test_the_forms_message_is_the_envelopes_say_so_both_are_one_sentence() -> None:
    challenge = _pending(ConfirmationKind.SOFT).challenge
    reworded = ToolEnvelope.because(ReasonCode.SOFT_CONFIRMATION_REQUIRED, say="Shall I open it?")
    silent = ToolEnvelope.silent(ReasonCode.SOFT_CONFIRMATION_REQUIRED)

    def message_of(envelope: ToolEnvelope) -> str:
        requests = to_input_required(PendingConfirmation(challenge, envelope)).input_requests
        assert requests is not None and list(requests) == [CONFIRM_KEY]
        params = requests[CONFIRM_KEY].params
        assert isinstance(params, types.ElicitRequestFormParams)
        return params.message

    assert message_of(reworded) == "Shall I open it?"
    assert message_of(silent) == PROMPT, "a form needs words: the challenge's own prompt"


def test_accept_with_confirm_true_is_a_yes() -> None:
    as_json = read_round(MODERN, STATE, YES)
    as_model = read_round(
        MODERN, STATE, {"confirm": types.ElicitResult(action="accept", content={"confirm": True})}
    )

    assert (
        as_json
        == as_model
        == ConfirmationRound(challenge_id=ChallengeId("challenge-1"), answer=SoftAnswer.ACCEPTED)
    )


@pytest.mark.parametrize(
    "response",
    [
        {"action": "decline"},
        {"action": "cancel"},
        {"action": "accept", "content": {"confirm": False}},
        {"action": "accept", "content": {"confirm": "true"}},
        {"action": "accept", "content": {"confirm": 1}},
        {"action": "accept", "content": {}},
        {"action": "accept", "content": None},
        {"action": "accept"},
        {"action": "ACCEPT", "content": {"confirm": True}},
        {"action": "decline", "content": {"confirm": True}},
        {"content": {"confirm": True}},
        {},
        "accept",
        True,
        None,
        types.ElicitResult(action="decline"),
        types.ElicitResult(action="cancel"),
        types.ElicitResult(action="accept", content={"confirm": False}),
        types.ElicitResult(action="accept", content={"confirm": "yes"}),
        types.ElicitResult(action="accept"),
        types.ListRootsResult(roots=[]),
    ],
)
def test_anything_but_an_explicit_yes_is_a_no(response: object) -> None:
    # A confirmation is never inferred: a malformed answer declines, it does not accept.
    found = read_round(MODERN, STATE, {"confirm": response})

    assert found.answer is SoftAnswer.DECLINED
    assert found.challenge_id == "challenge-1"


@pytest.mark.parametrize(
    "state",
    [
        "",
        "challenge-1",
        "not json {",
        "[]",
        '"challenge-1"',
        "null",
        "{}",
        '{"challenge_id": ""}',
        '{"challenge_id": 7}',
        '{"challenge_id": null}',
        '{"challenge_id": ["challenge-1"]}',
        '{"challenge": "challenge-1"}',
        '{"challenge_id": "challenge-1", "client_id": "lounge-node"}',
        json.dumps({"challenge_id": "c" * 600}),
        "[" * 5000,
    ],
)
def test_a_state_this_server_did_not_write_is_rejected(state: str) -> None:
    # The refusal rises out of the handler; the state boundary reports it with cause `parse`
    # and answers the client (test_confirmation_state.py).
    with pytest.raises(InvalidConfirmationState) as rejection:
        read_round(MODERN, state, YES)

    if len(state) > 4:
        assert state not in f"{rejection.value} {rejection.value!r}", "never quote the state"

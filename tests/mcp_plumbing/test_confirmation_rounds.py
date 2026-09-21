"""Confirmation rounds: what the client is sent, and how its retry is read."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from mcp import types

from haso_house.domain.challenges import Challenge, ChallengeBinding, ConfirmationKind
from haso_house.domain.confirmation import ConfirmationRound, PendingConfirmation, SoftAnswer
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ENVELOPE_META_KEY, ToolEnvelope
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, PolicyHash
from haso_house.domain.reasons import ReasonCode
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import ELM_EPOCH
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


def _wire(result: types.InputRequiredResult) -> dict[str, object]:
    return result.model_dump(by_alias=True, exclude_none=True, mode="json")


def test_a_soft_round_is_one_yes_or_no_form_a_state_and_the_envelope() -> None:
    pending = _pending(ConfirmationKind.SOFT)

    assert _wire(to_input_required(pending)) == {
        "resultType": "input_required",
        "requestState": '{"challenge_id":"challenge-1"}',
        "inputRequests": {
            "confirm": {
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
        },
        "_meta": {
            "io.github.haso-mcp/envelope": {
                "contract": 1,
                "status": "needs_confirmation",
                "say": PROMPT,
                "detail": {"kind": "soft", "expires_in_s": 45},
                "reason": "soft_confirmation_required",
            }
        },
    }


def test_a_witness_round_is_state_only_with_the_same_meta() -> None:
    # A client cannot answer a witness challenge: it speaks `say` once and retries.
    pending = _pending(ConfirmationKind.WITNESS)

    wire = _wire(to_input_required(pending))

    assert "inputRequests" not in wire
    assert wire["requestState"] == '{"challenge_id":"challenge-1"}'
    assert wire["_meta"] == {ENVELOPE_META_KEY: pending.envelope.to_wire()}
    assert pending.envelope.reason is ReasonCode.WITNESS_REQUIRED


@pytest.mark.parametrize("kind", list(ConfirmationKind))
def test_the_state_holds_the_challenge_id_and_nothing_else(kind: ConfirmationKind) -> None:
    # Whatever the state holds travels to the client and back. The seal hides it, but nothing
    # about the house, the targets or the prompt has any business being in there at all.
    state = to_input_required(_pending(kind)).request_state

    assert state is not None
    assert json.loads(state) == {"challenge_id": "challenge-1"}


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


def test_what_is_sent_is_read_back_as_the_retry_of_that_challenge() -> None:
    sent = to_input_required(_pending(ConfirmationKind.WITNESS)).request_state

    assert read_round(MODERN, sent, None) == ConfirmationRound(
        challenge_id=ChallengeId("challenge-1")
    )


def test_a_first_call_is_a_round_without_a_challenge() -> None:
    assert read_round(MODERN, None, None) == ConfirmationRound()
    # An answer without the state it answers is not an answer to anything.
    assert read_round(MODERN, None, YES) == ConfirmationRound()


@pytest.mark.parametrize("version", ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
def test_a_handshake_era_client_cannot_confirm(version: str) -> None:
    assert read_round(version, None, None) == ConfirmationRound(supported=False)
    assert read_round(version, STATE, YES) == ConfirmationRound(supported=False)


@pytest.mark.parametrize("version", [None, "", "2099-01-01", "latest"])
def test_an_unknown_protocol_version_cannot_confirm_either(version: str | None) -> None:
    # Minting a challenge nobody can answer would only burn the client's mint budget.
    assert not read_round(version, None, None).supported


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


@pytest.mark.parametrize("responses", [None, {}, {"other": {"action": "accept"}}])
def test_a_retry_without_an_answer_under_the_forms_key_carries_none(
    responses: dict[str, object] | None,
) -> None:
    # Every witness poll looks like this, and so does a soft retry that is still waiting.
    found = read_round(MODERN, STATE, responses)

    assert found == ConfirmationRound(challenge_id=ChallengeId("challenge-1"), answer=None)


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
    # and answers the client (test_state_boundary.py).
    with pytest.raises(InvalidConfirmationState) as rejection:
        read_round(MODERN, state, YES)

    if len(state) > 4:
        assert state not in f"{rejection.value} {rejection.value!r}", "never quote the state"

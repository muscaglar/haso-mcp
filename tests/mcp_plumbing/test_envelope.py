"""The ToolEnvelope on the protocol: structured content, the same JSON as text, never an error."""

from __future__ import annotations

import json
from types import MappingProxyType

import pytest
from mcp import types

from haso_house.domain.envelope import (
    ENVELOPE_META_KEY,
    REASON_STATUS,
    EnvelopeStatus,
    ToolEnvelope,
)
from haso_house.domain.reasons import ReasonCode
from haso_mcp.envelope import envelope_meta, to_call_result

PARTIAL = ToolEnvelope.because(
    ReasonCode.SOME_CALLS_FAILED,
    detail={"changed": ["light.kitchen_ceiling"], "failed": ["light.kitchen_counter"]},
)


def _text_of(result: types.CallToolResult) -> str:
    (block,) = result.content
    assert isinstance(block, types.TextContent)
    return block.text


def test_the_structured_content_is_the_envelopes_wire_form() -> None:
    result = to_call_result(PARTIAL)

    assert result.structured_content == PARTIAL.to_wire()
    assert result.structured_content == {
        "contract": 1,
        "status": "partial",
        "say": "I did some of that, but not everything responded.",
        "detail": {"changed": ["light.kitchen_ceiling"], "failed": ["light.kitchen_counter"]},
        "reason": "some_calls_failed",
    }


def test_the_same_json_is_repeated_as_the_only_text_block() -> None:
    result = to_call_result(PARTIAL)

    assert json.loads(_text_of(result)) == result.structured_content


def test_a_complete_success_is_an_envelope_with_nothing_to_say() -> None:
    result = to_call_result(ToolEnvelope.ok())

    assert result.structured_content == {"contract": 1, "status": "ok"}
    assert json.loads(_text_of(result)) == {"contract": 1, "status": "ok"}


@pytest.mark.parametrize("reason", list(ReasonCode))
def test_no_reason_code_is_ever_a_protocol_error(reason: ReasonCode) -> None:
    # A refusal is a normal result: the client must be able to read `status` and speak `say`.
    result = to_call_result(ToolEnvelope.because(reason))

    assert result.is_error is False
    assert result.structured_content["reason"] == reason.value


def test_every_status_was_covered_by_the_reason_codes_above() -> None:
    assert {REASON_STATUS[reason] for reason in ReasonCode} | {EnvelopeStatus.OK} == set(
        EnvelopeStatus
    )
    assert to_call_result(ToolEnvelope.ok()).is_error is False


def test_the_wire_result_is_a_complete_tool_result_with_camel_case_names() -> None:
    dumped = to_call_result(PARTIAL).model_dump(by_alias=True, exclude_none=True, mode="json")

    assert dumped["isError"] is False
    assert dumped["structuredContent"] == PARTIAL.to_wire()
    assert dumped["resultType"] == "complete"


def test_frozen_detail_is_copied_into_plain_json() -> None:
    # Domain values are read-only mappings and tuples; neither json nor the SDK promises to
    # serialise those, and nothing the SDK does to a result may reach back into a domain value.
    detail = {
        "rows": ({"entity_id": "light.hallway_ceiling", "counts": MappingProxyType({"on": 2})},)
    }
    envelope = ToolEnvelope.ok(detail=detail)

    result = to_call_result(envelope)

    expected = {"rows": [{"entity_id": "light.hallway_ceiling", "counts": {"on": 2}}]}
    assert result.structured_content["detail"] == expected
    assert json.loads(_text_of(result))["detail"] == expected
    assert type(result.structured_content["detail"]["rows"]) is list
    result.structured_content["detail"]["rows"].clear()
    assert envelope.detail is not None and len(envelope.detail["rows"]) == 1  # type: ignore[arg-type]  # a JSON array


def test_text_a_person_can_read_is_not_escaped_into_ascii() -> None:
    result = to_call_result(ToolEnvelope.ok(say="Heizung auf 21 °C gestellt."))

    assert "21 °C" in _text_of(result)


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_a_number_json_cannot_carry_is_a_bug_and_is_not_sent(number: float) -> None:
    envelope = ToolEnvelope.ok(detail={"rows": [{"mean": number}]})

    with pytest.raises(ValueError, match="JSON"):
        to_call_result(envelope)


def test_a_confirmation_round_carries_the_envelope_under_its_meta_key() -> None:
    envelope = ToolEnvelope.because(
        ReasonCode.WITNESS_REQUIRED, detail={"kind": "witness", "expires_in_s": 45}
    )

    meta = envelope_meta(envelope)

    assert meta == {"io.github.haso-mcp/envelope": envelope.to_wire()}
    assert list(meta) == [ENVELOPE_META_KEY]
    assert json.loads(json.dumps(meta)) == meta

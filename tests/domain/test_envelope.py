from __future__ import annotations

import re
from pathlib import Path

import pytest

from haso_house.domain import (
    CONTRACT_MIN,
    CONTRACT_VERSION,
    DEFAULT_SAY,
    ENVELOPE_META_KEY,
    REASON_STATUS,
    EnvelopeFormatError,
    EnvelopeStatus,
    InvalidValueError,
    ReasonCode,
    ToolEnvelope,
    say_for,
)


def test_the_contract_version_is_one_and_the_meta_key_is_the_documented_one() -> None:
    assert (CONTRACT_MIN, CONTRACT_VERSION) == (1, 1)
    assert ENVELOPE_META_KEY == "io.github.haso-mcp/envelope"


def test_the_statuses_are_exactly_the_six_of_the_contract() -> None:
    assert {status.value for status in EnvelopeStatus} == {
        "ok", "partial", "refused", "needs_confirmation", "unavailable", "miss",
    }  # fmt: skip


def test_every_reason_has_wording_and_none_belongs_to_ok() -> None:
    assert set(DEFAULT_SAY) == set(ReasonCode)
    assert EnvelopeStatus.OK not in REASON_STATUS.values()


def test_the_documented_reason_codes_and_their_statuses_are_exactly_the_ones_in_the_code() -> None:
    """A code is never renamed or moved: the table of docs/CONTRACTS.md pins the wire strings."""
    contracts = Path(__file__).resolve().parents[2] / "docs" / "CONTRACTS.md"
    text = contracts.read_text(encoding="utf-8")
    table = text.split("\n### Reason codes\n", 1)[1].split("\n**", 1)[0]
    documented: dict[str, str] = {}
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        status = re.match(r"`([^`]+)`", cells[0])  # "`refused` (not allowed)" -> refused
        if status is None or len(cells) != 2:
            continue
        for code in re.findall(r"`([^`]+)`", cells[1]):
            assert code not in documented, f"{code} is documented twice"
            documented[code] = status.group(1)

    assert documented == {code.value: REASON_STATUS[code].value for code in ReasonCode}


@pytest.mark.parametrize(
    ("reason", "status"),
    [
        (ReasonCode.NEVER_TIER, EnvelopeStatus.REFUSED),
        (ReasonCode.OUT_OF_SCOPE, EnvelopeStatus.REFUSED),
        (ReasonCode.UNKNOWN_CLIENT, EnvelopeStatus.REFUSED),
        (ReasonCode.WITNESS_REQUIRED, EnvelopeStatus.NEEDS_CONFIRMATION),
        (ReasonCode.SOFT_CONFIRMATION_REQUIRED, EnvelopeStatus.NEEDS_CONFIRMATION),
        (ReasonCode.HOUSE_NOT_SYNCED, EnvelopeStatus.UNAVAILABLE),
        (ReasonCode.AUDIT_UNAVAILABLE, EnvelopeStatus.UNAVAILABLE),
        (ReasonCode.SOME_CALLS_FAILED, EnvelopeStatus.PARTIAL),
        (ReasonCode.NOT_RECOGNISED, EnvelopeStatus.MISS),
    ],
)
def test_the_status_follows_from_the_reason(reason: ReasonCode, status: EnvelopeStatus) -> None:
    envelope = ToolEnvelope.because(reason)

    assert envelope.status is status
    assert envelope.reason is reason
    assert envelope.say == say_for(reason)


def test_a_fast_path_miss_says_nothing_so_the_client_falls_through() -> None:
    assert ToolEnvelope.because(ReasonCode.NOT_RECOGNISED).say is None
    assert say_for(ReasonCode.NOT_ACTIONABLE) is None


def test_any_reason_can_be_answered_silently_when_the_words_go_on_to_a_model() -> None:
    spoken = ToolEnvelope.because(ReasonCode.NO_MATCH)
    silent = ToolEnvelope.silent(ReasonCode.NO_MATCH, {"intent": "HassTurnOn"})

    assert spoken.say == "I couldn't find anything like that."
    assert (silent.status, silent.reason, silent.say) == (spoken.status, spoken.reason, None)
    assert silent.detail == {"intent": "HassTurnOn"}
    assert "say" not in silent.to_wire()


def test_out_of_scope_and_missing_scope_sound_the_same_so_nothing_leaks() -> None:
    assert say_for(ReasonCode.OUT_OF_SCOPE) == say_for(ReasonCode.SCOPE_MISSING)


def test_every_status_but_ok_needs_a_reason() -> None:
    with pytest.raises(InvalidValueError):
        ToolEnvelope(EnvelopeStatus.REFUSED)
    assert ToolEnvelope.ok().reason is None


def test_a_reason_cannot_explain_another_status() -> None:
    with pytest.raises(InvalidValueError):
        ToolEnvelope(EnvelopeStatus.OK, reason=ReasonCode.NEVER_TIER)
    with pytest.raises(InvalidValueError):
        ToolEnvelope(EnvelopeStatus.MISS, reason=ReasonCode.RATE_LIMITED)


def test_specific_wording_overrides_the_default() -> None:
    envelope = ToolEnvelope.because(
        ReasonCode.WITNESS_REQUIRED, say="Press the button to open the blind."
    )

    assert envelope.say == "Press the button to open the blind."


def test_the_wire_form_omits_absent_fields() -> None:
    assert ToolEnvelope.ok().to_wire() == {"contract": 1, "status": "ok"}
    full = ToolEnvelope.ok("Done.", {"changed": ["light.kitchen_ceiling"]}).to_wire()
    assert full == {
        "contract": 1,
        "status": "ok",
        "say": "Done.",
        "detail": {"changed": ["light.kitchen_ceiling"]},
    }


def test_detail_is_frozen() -> None:
    envelope = ToolEnvelope.ok(detail={"changed": []})

    assert envelope.detail is not None
    with pytest.raises(TypeError):
        envelope.detail["changed"] = ["x"]  # type: ignore[index]  # the assignment is the test


@pytest.mark.parametrize(
    "envelope",
    [
        ToolEnvelope.ok(),
        ToolEnvelope.ok("Done.", {"changed": ["light.kitchen_ceiling"]}),
        ToolEnvelope.because(ReasonCode.NEVER_TIER, detail={"blocked": ["lock.front_door"]}),
        ToolEnvelope.because(ReasonCode.NOT_RECOGNISED),
    ],
)
def test_an_envelope_survives_the_wire(envelope: ToolEnvelope) -> None:
    assert ToolEnvelope.from_wire(envelope.to_wire()) == envelope


def test_an_explicit_null_reads_as_an_absent_optional_field() -> None:
    wire = {"contract": 1, "status": "ok", "say": None, "detail": None, "reason": None}

    assert ToolEnvelope.from_wire(wire) == ToolEnvelope.ok()


def test_every_refusal_outage_and_partial_result_has_something_to_say() -> None:
    spoken = {EnvelopeStatus.REFUSED, EnvelopeStatus.UNAVAILABLE, EnvelopeStatus.PARTIAL}

    silent = [
        reason
        for reason, status in REASON_STATUS.items()
        if status in spoken and not ToolEnvelope.because(reason).say
    ]

    assert not silent


@pytest.mark.parametrize(
    "wire",
    [
        None,
        [],
        "ok",
        {},
        {"status": "ok"},
        {"contract": 0, "status": "ok"},
        {"contract": 2, "status": "ok"},
        {"contract": True, "status": "ok"},
        {"contract": "1", "status": "ok"},
        {"contract": 1},
        {"contract": 1, "status": "done"},
        {"contract": 1, "status": "refused"},
        {"contract": 1, "status": "refused", "reason": "because"},
        {"contract": 1, "status": "ok", "reason": "never_tier"},
        {"contract": 1, "status": "ok", "say": 5},
        {"contract": 1, "status": "ok", "detail": ["not", "an", "object"]},
    ],
)
def test_a_malformed_wire_object_is_a_format_error(wire: object) -> None:
    with pytest.raises(EnvelopeFormatError):
        ToolEnvelope.from_wire(wire)

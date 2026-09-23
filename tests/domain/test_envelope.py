from __future__ import annotations

import re
from pathlib import Path

import pytest

from haso_house.domain import (
    DEFAULT_SAY,
    REASON_STATUS,
    EnvelopeStatus,
    InvalidValueError,
    ReasonCode,
    ToolEnvelope,
    say_for,
)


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


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (EnvelopeStatus.REFUSED, None),
        (EnvelopeStatus.OK, ReasonCode.NEVER_TIER),
        (EnvelopeStatus.MISS, ReasonCode.RATE_LIMITED),
    ],
)
def test_every_status_but_ok_needs_a_reason_of_its_own(
    status: EnvelopeStatus, reason: ReasonCode | None
) -> None:
    with pytest.raises(InvalidValueError):
        ToolEnvelope(status, reason=reason)
    assert ToolEnvelope.ok().reason is None


def test_the_wire_form_omits_absent_fields() -> None:
    assert ToolEnvelope.ok().to_wire() == {"contract": 1, "status": "ok"}
    full = ToolEnvelope.ok("Done.", {"changed": ["light.kitchen_ceiling"]}).to_wire()
    assert full == {
        "contract": 1,
        "status": "ok",
        "say": "Done.",
        "detail": {"changed": ["light.kitchen_ceiling"]},
    }


def test_every_refusal_outage_and_partial_result_has_something_to_say() -> None:
    spoken = {EnvelopeStatus.REFUSED, EnvelopeStatus.UNAVAILABLE, EnvelopeStatus.PARTIAL}

    silent = [
        reason
        for reason, status in REASON_STATUS.items()
        if status in spoken and not ToolEnvelope.because(reason).say
    ]

    assert not silent

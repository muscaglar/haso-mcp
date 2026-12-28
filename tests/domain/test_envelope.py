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
)


def test_every_reason_has_wording_and_none_belongs_to_ok() -> None:
    assert set(DEFAULT_SAY) == set(ReasonCode)
    assert EnvelopeStatus.OK not in REASON_STATUS.values()


def test_a_refusal_for_want_of_an_audit_line_names_the_cause_and_promises_nothing() -> None:
    """A full disk is full tomorrow too: "try again shortly" would be every answer of every day."""
    said = ToolEnvelope.because(ReasonCode.AUDIT_UNAVAILABLE).say

    assert said is not None
    assert "can't write down" in said and "disk" in said
    assert "shortly" not in said and "again" not in said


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


def test_every_refusal_outage_and_partial_result_has_something_to_say() -> None:
    spoken = {EnvelopeStatus.REFUSED, EnvelopeStatus.UNAVAILABLE, EnvelopeStatus.PARTIAL}

    silent = [
        reason
        for reason, status in REASON_STATUS.items()
        if status in spoken and not ToolEnvelope.because(reason).say
    ]

    assert not silent

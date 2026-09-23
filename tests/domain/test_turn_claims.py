"""A client's claims can only raise suspicion. Anything unusable is read as the worst claim."""

from __future__ import annotations

import pytest

from haso_house.domain import TurnClaims

GOOD: dict[str, object] = {
    "session_id": "session-1",
    "wake_word": True,
    "tainted": False,
    "sources": ["house", "timer"],
    "transcript": "set the heating to twenty one",
}


def test_a_well_formed_claim_is_read_as_it_was_sent() -> None:
    claims = TurnClaims.from_meta(GOOD)

    assert claims.well_formed
    assert claims.session_id == "session-1"
    assert claims.sources == ("house", "timer")
    assert claims.transcript == "set the heating to twenty one"
    assert not claims.media_playing, "absent means no media"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "tainted=false",
        [],
        {},
        {**GOOD, "session_id": ""},
        {**GOOD, "session_id": 7},
        {**GOOD, "session_id": "s" * 129},
        {**GOOD, "wake_word": "yes"},
        {**GOOD, "tainted": 0},
        {**GOOD, "tainted": None},
        {**GOOD, "media_playing": "no"},
        {**GOOD, "sources": "house"},
        {**GOOD, "sources": ["house", 3]},
        {**GOOD, "sources": ["x" * 65]},
        {**GOOD, "sources": ["s"] * 17},
        {**GOOD, "transcript": None},
        {**GOOD, "transcript": "x" * 2001},
        {key: value for key, value in GOOD.items() if key != "tainted"},
        {key: value for key, value in GOOD.items() if key != "wake_word"},
    ],
)
def test_a_missing_or_malformed_claim_counts_as_tainted_with_no_wake_word(value: object) -> None:
    claims = TurnClaims.from_meta(value)

    assert claims == TurnClaims.untrusted()
    assert claims.tainted
    assert not claims.wake_word
    assert claims.session_id is None
    assert not claims.well_formed

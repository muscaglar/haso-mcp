"""A client's claims can only raise suspicion. Anything unusable is read as the worst claim."""

from __future__ import annotations

import pytest

from haso_house.domain import TURN_META_KEY, TaintCause, TurnClaims

GOOD: dict[str, object] = {
    "session_id": "session-1",
    "wake_word": True,
    "tainted": False,
    "sources": ["house", "timer"],
    "transcript": "set the heating to twenty one",
}


def test_the_meta_key_is_the_documented_public_contract() -> None:
    assert TURN_META_KEY == "io.github.voice-node/turn"


def test_a_well_formed_claim_is_read_as_it_was_sent() -> None:
    claims = TurnClaims.from_meta(GOOD)

    assert claims.well_formed
    assert claims.session_id == "session-1"
    assert claims.wake_word
    assert not claims.tainted
    assert claims.sources == ("house", "timer")
    assert claims.transcript == "set the heating to twenty one"
    assert not claims.media_playing


def test_the_optional_media_claim_is_read_when_present() -> None:
    assert TurnClaims.from_meta({**GOOD, "media_playing": True}).media_playing


def test_unknown_extra_fields_are_tolerated_so_the_contract_can_grow() -> None:
    assert TurnClaims.from_meta({**GOOD, "speaker": "someone", "future": 1}).well_formed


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


def test_there_is_no_way_to_claim_a_speaker_identity() -> None:
    assert "speaker" not in TurnClaims.__dataclass_fields__
    assert not {name for name in TurnClaims.__dataclass_fields__ if "identity" in name}


def test_taint_causes_are_a_bounded_vocabulary() -> None:
    assert {cause.value for cause in TaintCause} == {
        "claimed",
        "forgotten_taint",
        "household_read",
        "malformed_claim",
        "outbox_delivery",
    }


def test_a_hypothetical_question_is_asked_as_a_clean_wake_word_turn() -> None:
    claims = TurnClaims.attended("set the heating to twenty three")

    assert (claims.wake_word, claims.tainted, claims.session_id) == (True, False, None)
    assert claims.transcript == "set the heating to twenty three"
    assert claims.well_formed
    assert TurnClaims.attended().transcript == ""

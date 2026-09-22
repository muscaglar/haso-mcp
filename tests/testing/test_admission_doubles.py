"""The taint ledger's promises, held against the double AND the real SessionTaint.

Whether a session counts as tainted decides the tier of every actuation, and the use cases are
tested on the double: where it is kinder than SessionTaint, those tests prove nothing.
SessionTaint's own tests hold the fine print (retention, the per-client cap, telemetry).
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import ClientId, SessionId, TaintCause, TurnClaims
from haso_house.ports import TaintLedger
from haso_house.taint import SessionTaint
from haso_house.testing import FakeClock, RecordingTaintLedger, RecordingTelemetry, clean_claims

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")


@pytest.fixture(params=["double", "real"])
def ledger(request: pytest.FixtureRequest) -> TaintLedger:
    if request.param == "double":
        return RecordingTaintLedger()
    return SessionTaint(FakeClock(), RecordingTelemetry())


def _claiming_taint(session: str) -> TurnClaims:
    return replace(clean_claims(session), tainted=True)


def test_a_claim_can_only_raise_the_taint_of_its_session(ledger: TaintLedger) -> None:
    assert not ledger.observe(KITCHEN, clean_claims("s-1"))
    assert ledger.observe(KITCHEN, _claiming_taint("s-1"))
    assert ledger.observe(KITCHEN, clean_claims("s-1")), "a clean claim never cleans a session"
    assert not ledger.observe(KITCHEN, clean_claims("s-2")), "a fresh session is clean"
    assert not ledger.observe(LOUNGE, clean_claims("s-1")), "keyed by client too"


def test_a_claim_without_a_session_counts_as_tainted_but_taints_no_session(
    ledger: TaintLedger,
) -> None:
    ledger.observe(KITCHEN, clean_claims("s-1"))

    assert ledger.observe(KITCHEN, TurnClaims.untrusted())
    assert ledger.peek(KITCHEN, TurnClaims.untrusted())

    assert not ledger.observe(KITCHEN, clean_claims("s-1")), "the session in use stays clean"


def test_a_malformed_claim_counts_as_tainted_even_when_it_names_a_session(
    ledger: TaintLedger,
) -> None:
    malformed = replace(clean_claims("s-1"), well_formed=False)

    assert ledger.peek(KITCHEN, malformed)
    assert ledger.observe(KITCHEN, malformed)
    assert not ledger.observe(KITCHEN, clean_claims("s-1")), "and it taints no session"


def test_a_dry_run_is_told_the_taint_and_leaves_nothing_behind(ledger: TaintLedger) -> None:
    ledger.observe(KITCHEN, _claiming_taint("s-1"))

    assert ledger.peek(KITCHEN, clean_claims("s-1")), "the session is held as tainted"
    assert not ledger.peek(KITCHEN, clean_claims("s-2"))
    assert ledger.peek(KITCHEN, _claiming_taint("s-2")), "the claim itself says so"

    assert not ledger.observe(KITCHEN, clean_claims("s-2")), "the peek tainted nothing"
    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)
    assert not ledger.peek(KITCHEN, clean_claims("s-3")), "a session only peeked at was never seen"


def test_the_server_can_taint_one_session_whether_it_knew_it_or_not(ledger: TaintLedger) -> None:
    ledger.observe(KITCHEN, clean_claims("s-1"))

    ledger.taint_session(KITCHEN, SessionId("s-1"), TaintCause.HOUSEHOLD_READ)
    ledger.taint_session(KITCHEN, SessionId("s-9"), TaintCause.HOUSEHOLD_READ)

    assert ledger.observe(KITCHEN, clean_claims("s-1"))
    assert ledger.observe(KITCHEN, clean_claims("s-9")), "a session first heard of this way"
    assert not ledger.observe(KITCHEN, clean_claims("s-2"))
    assert not ledger.observe(LOUNGE, clean_claims("s-1")), "another client's session of that name"


def test_a_delivered_announcement_taints_every_known_session_of_that_client_only(
    ledger: TaintLedger,
) -> None:
    ledger.observe(KITCHEN, clean_claims("s-1"))
    ledger.observe(KITCHEN, clean_claims("s-2"))
    ledger.observe(LOUNGE, clean_claims("s-1"))

    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)

    assert ledger.observe(KITCHEN, clean_claims("s-1"))
    assert ledger.observe(KITCHEN, clean_claims("s-2"))
    assert not ledger.observe(LOUNGE, clean_claims("s-1"))
    assert not ledger.observe(KITCHEN, clean_claims("s-3")), "a session begun afterwards is clean"

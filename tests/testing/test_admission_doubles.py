"""The doubles of the call guard, the rate limiter and the taint ledger."""

from __future__ import annotations

from haso_house.domain.entry_points import EntryPoint, RateBucket
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TaintCause, TurnClaims
from haso_house.ports.admission import CallGuard
from haso_house.ports.client_state import RateLimiter, TaintLedger
from haso_house.testing.builders import call_context, clean_claims
from haso_house.testing.elm_cottage import kitchen_node, lounge_node
from haso_house.testing.recording_guard import (
    OpenLimiter,
    RecordingCallGuard,
    RecordingTaintLedger,
)

CTX = call_context(kitchen_node(), EntryPoint.ACT)
KITCHEN = ClientId("kitchen-node")


async def test_the_guard_admits_everything_and_remembers_every_call() -> None:
    guard = RecordingCallGuard()
    port: CallGuard = guard
    answer = ToolEnvelope.ok()

    assert port.admit(CTX) is None
    assert port.admit(CTX, charge=False) is None
    assert port.charge(CTX) is None
    assert await port.conclude(CTX, answer, 0.0, tainted=True, text="lights on") is answer

    assert guard.admitted == [(CTX, True), (CTX, False)]
    assert guard.charged == [CTX]
    (conclusion,) = guard.concluded
    assert (conclusion.envelope, conclusion.tainted, conclusion.text) == (answer, True, "lights on")


def test_the_guard_can_be_told_to_refuse() -> None:
    guard = RecordingCallGuard()
    guard.refusal = ToolEnvelope.because(ReasonCode.SCOPE_MISSING)
    guard.charge_refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)

    assert guard.admit(CTX) is guard.refusal
    assert guard.charge(CTX) is guard.charge_refusal


def test_the_limiter_has_tokens_until_a_test_empties_a_bucket() -> None:
    limiter = OpenLimiter()
    port: RateLimiter = limiter

    assert port.try_acquire(kitchen_node(), RateBucket.HOUSE_ACT) == 0.0
    limiter.empty.add(RateBucket.HOUSE_ACT)
    assert port.try_acquire(kitchen_node(), RateBucket.HOUSE_ACT) == limiter.retry_after_s
    assert port.try_acquire(kitchen_node(), RateBucket.HOUSE_READ) == 0.0
    assert limiter.acquired[0] == (KITCHEN, RateBucket.HOUSE_ACT)


def test_the_mint_cap_is_separate_and_can_run_out() -> None:
    limiter = OpenLimiter()
    assert limiter.try_mint(kitchen_node())

    limiter.mints_left = 1

    assert limiter.try_mint(kitchen_node())
    assert not limiter.try_mint(kitchen_node())


def test_a_claim_can_only_raise_the_taint_of_its_session() -> None:
    ledger = RecordingTaintLedger()
    port: TaintLedger = ledger
    tainted = TurnClaims(clean_claims("s-1").session_id, True, True, (), "")

    assert not port.observe(KITCHEN, clean_claims("s-1"))
    assert port.observe(KITCHEN, tainted)
    assert port.observe(KITCHEN, clean_claims("s-1")), "a clean claim never cleans a session"
    assert not port.observe(KITCHEN, clean_claims("s-2")), "a fresh session is clean"
    assert not port.observe(lounge_node().client_id, clean_claims("s-1")), "keyed by client too"
    assert port.observe(KITCHEN, TurnClaims.untrusted()), "an unusable claim counts as tainted"


def test_a_claim_without_a_session_counts_as_tainted_but_taints_no_session() -> None:
    # No session id means there is no session to taint: the CALL counts as tainted, nothing is kept.
    ledger = RecordingTaintLedger()
    ledger.observe(KITCHEN, clean_claims("s-1"))

    assert ledger.observe(KITCHEN, TurnClaims.untrusted())

    assert ledger.tainted == set()
    assert not ledger.observe(KITCHEN, clean_claims("s-1")), "the session in use stays clean"


def test_a_delivered_announcement_taints_every_known_session_of_that_client_only() -> None:
    ledger = RecordingTaintLedger()
    lounge = lounge_node().client_id
    ledger.observe(KITCHEN, clean_claims("s-1"))
    ledger.observe(KITCHEN, clean_claims("s-2"))
    ledger.observe(lounge, clean_claims("s-1"))

    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)

    assert ledger.observe(KITCHEN, clean_claims("s-1"))
    assert ledger.observe(KITCHEN, clean_claims("s-2"))
    assert not ledger.observe(lounge, clean_claims("s-1"))
    assert not ledger.observe(KITCHEN, clean_claims("s-3")), "a session begun afterwards is clean"
    assert ledger.swept == [(KITCHEN, TaintCause.OUTBOX_DELIVERY)]

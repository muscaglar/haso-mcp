"""The bounds of the taint mirror: what it forgets, and why forgetting never cleans.

The default retention (an hour) and the default cap (64 sessions a client) are written as
literals, never read from the class: a test that scales with a figure cannot notice it change.
"""

from __future__ import annotations

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, SessionId
from haso_house.domain.turn import TaintCause, TurnClaims
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.taint import SessionTaint
from haso_house.testing.builders import clean_claims
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
RETENTION_S = 3600.0


def tainted_claims(session_id: str = "session-1") -> TurnClaims:
    return TurnClaims(
        SessionId(session_id), wake_word=True, tainted=True, sources=(), transcript=""
    )


@pytest.fixture
def ledger(clock: FakeClock, telemetry: RecordingTelemetry) -> SessionTaint:
    return SessionTaint(clock, telemetry)


async def test_a_session_is_forgotten_a_retention_time_after_its_last_observation(
    clock: FakeClock, ledger: SessionTaint
) -> None:
    ledger.observe(KITCHEN, tainted_claims())
    await clock.advance(RETENTION_S - 1)
    assert ledger.observe(KITCHEN, clean_claims()), "seen again: the retention starts over"

    await clock.advance(RETENTION_S - 1)
    assert ledger.observe(KITCHEN, clean_claims()), "counted from the LAST observation"

    await clock.advance(RETENTION_S)
    assert not ledger.observe(KITCHEN, clean_claims()), "unseen for the retention time: forgotten"


async def test_a_sweep_is_not_an_observation_it_does_not_extend_a_sessions_life(
    clock: FakeClock, ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.observe(KITCHEN, clean_claims("old"))
    await clock.advance(RETENTION_S - 10)
    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)
    assert telemetry.total(MetricName.TAINT_RAISED) == 1, "still remembered, so the sweep got it"

    await clock.advance(10)

    assert not ledger.observe(KITCHEN, clean_claims("old")), "forgotten on time all the same"


async def test_a_sweep_skips_a_session_that_is_already_forgotten(
    clock: FakeClock, ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.observe(KITCHEN, clean_claims("old"))
    await clock.advance(RETENTION_S)

    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)

    # Nothing is tainted and nothing is reported for a session that no longer exists.
    assert telemetry.events_named(LogEvent.TAINT_RAISED) == []
    assert telemetry.total(MetricName.TAINT_RAISED) == 0


async def test_forgetting_never_cleans_a_tainted_session_pushed_out_by_the_cap_stays_tainted(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ledger = SessionTaint(clock, telemetry, retention_s=RETENTION_S, max_sessions_per_client=3)
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    ledger.observe(LOUNGE, clean_claims("lounge-1"))
    for number in range(3):
        await clock.advance(1)
        assert not ledger.observe(KITCHEN, clean_claims(f"flood-{number}"))

    # "dirty" has been pushed out. The mirror cannot tell it from a new session any more, so
    # every unknown session of THIS client counts as tainted: the flood laundered nothing.
    assert ledger.observe(KITCHEN, clean_claims("dirty"))
    assert ledger.observe(KITCHEN, clean_claims("never-seen"))
    assert not ledger.observe(KITCHEN, clean_claims("flood-2")), "a KNOWN clean session is clean"
    assert not ledger.observe(LOUNGE, clean_claims("lounge-2")), "no other client is distrusted"
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.CLAIMED) == 3
    assert telemetry.events_named(LogEvent.TAINT_CLAIM_CONTRADICTED) == [], (
        "a session first seen while distrusted contradicts nothing the client could know"
    )


async def test_the_distrust_ends_a_retention_time_after_the_tainted_session_was_pushed_out(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ledger = SessionTaint(clock, telemetry, retention_s=RETENTION_S, max_sessions_per_client=2)
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    ledger.observe(KITCHEN, clean_claims("a"))
    ledger.observe(KITCHEN, clean_claims("b"))  # pushes "dirty" out

    await clock.advance(RETENTION_S - 1)
    assert ledger.observe(KITCHEN, clean_claims("just-before")), "still inside the window"

    await clock.advance(RETENTION_S)
    assert not ledger.observe(KITCHEN, clean_claims("long-after")), "the way back is time"


async def test_a_session_presumed_tainted_is_held_as_tainted_from_then_on(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ledger = SessionTaint(clock, telemetry, retention_s=RETENTION_S, max_sessions_per_client=2)
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    ledger.observe(KITCHEN, clean_claims("a"))
    ledger.observe(KITCHEN, clean_claims("b"))
    assert ledger.observe(KITCHEN, clean_claims("presumed"))

    # Seen often enough to be remembered beyond the window, it never turns clean (monotone).
    for _ in range(3):
        await clock.advance(RETENTION_S / 2)
        assert ledger.observe(KITCHEN, clean_claims("presumed"))
    assert len(telemetry.events_named(LogEvent.TAINT_CLAIM_CONTRADICTED)) == 3


def test_a_client_is_remembered_sixty_four_sessions_by_default(ledger: SessionTaint) -> None:
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    for number in range(64):
        assert not ledger.observe(KITCHEN, clean_claims(f"s-{number}")), (
            "a new session is clean for as long as the tainted one is still held"
        )

    # The 65th session pushed the tainted one out; from here on the unknown is distrusted.
    assert ledger.observe(KITCHEN, clean_claims("never-seen"))


def test_pushing_out_a_clean_session_distrusts_nobody(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ledger = SessionTaint(clock, telemetry, max_sessions_per_client=2)
    for name in ("a", "b", "c"):
        ledger.observe(KITCHEN, clean_claims(name))

    assert not ledger.observe(KITCHEN, clean_claims("a")), "forgotten while clean: still clean"
    assert telemetry.events == []


def test_the_cap_pushes_out_the_session_observed_longest_ago(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ledger = SessionTaint(clock, telemetry, max_sessions_per_client=2)
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    ledger.observe(KITCHEN, clean_claims("a"))
    ledger.observe(KITCHEN, tainted_claims("dirty"))  # observed again: "a" is now the oldest

    ledger.observe(KITCHEN, clean_claims("b"))

    # Had the tainted session gone instead, this unknown session would count as tainted.
    assert not ledger.observe(KITCHEN, clean_claims("c")), "only the clean session was pushed out"


@pytest.mark.parametrize(
    ("retention_s", "cap"), [(0.0, 64), (-1.0, 64), (3600.0, 0)], ids=["zero", "negative", "cap"]
)
def test_bounds_that_would_forget_everything_are_refused(retention_s: float, cap: int) -> None:
    with pytest.raises(InvalidValueError):
        SessionTaint(
            FakeClock(), RecordingTelemetry(), retention_s=retention_s, max_sessions_per_client=cap
        )

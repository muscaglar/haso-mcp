"""The session taint mirror: claims only raise, and forgetting never cleans."""

from __future__ import annotations

import pytest

from haso_house.domain.ids import ClientId, SessionId
from haso_house.domain.turn import TaintCause, TurnClaims
from haso_house.ports.client_state import TaintLedger
from haso_house.ports.telemetry_events import LogEvent, LogLevel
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


def test_the_mirror_is_a_taint_ledger(ledger: SessionTaint) -> None:
    port: TaintLedger = ledger

    assert not port.observe(KITCHEN, clean_claims())


def test_a_clean_session_stays_clean_and_reports_nothing(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    assert not ledger.observe(KITCHEN, clean_claims())
    assert not ledger.observe(KITCHEN, clean_claims())

    assert telemetry.events == []
    assert telemetry.metrics == []


def test_a_tainted_claim_taints_the_session_and_is_reported_once(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    assert ledger.observe(KITCHEN, tainted_claims())
    assert ledger.observe(KITCHEN, tainted_claims())

    (raised,) = telemetry.events_named(LogEvent.TAINT_RAISED)
    assert raised.fields == {"cause": TaintCause.CLAIMED}
    assert raised.level is LogLevel.INFO
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.CLAIMED) == 1


def test_a_claim_can_only_raise_a_clean_claim_never_cleans_a_tainted_session(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.observe(KITCHEN, tainted_claims())

    assert ledger.observe(KITCHEN, clean_claims()), "tainted=False must not clean the session"
    assert ledger.observe(KITCHEN, clean_claims()), "and it stays tainted"

    contradicted = telemetry.events_named(LogEvent.TAINT_CLAIM_CONTRADICTED)
    assert len(contradicted) == 2
    assert contradicted[0].level is LogLevel.WARNING
    assert contradicted[0].fields == {}
    assert telemetry.total(MetricName.TAINT_CONTRADICTIONS) == 2


def test_an_honest_tainted_claim_is_not_a_contradiction(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.observe(KITCHEN, tainted_claims())
    ledger.observe(KITCHEN, tainted_claims())

    assert telemetry.events_named(LogEvent.TAINT_CLAIM_CONTRADICTED) == []
    assert telemetry.total(MetricName.TAINT_CONTRADICTIONS) == 0


def test_an_unusable_claim_is_tainted_as_malformed_taints_nothing_else_and_cleans_nothing(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.observe(KITCHEN, clean_claims("clean"))
    ledger.observe(KITCHEN, tainted_claims("dirty"))

    assert ledger.observe(KITCHEN, TurnClaims.untrusted())

    assert not ledger.observe(KITCHEN, clean_claims("clean")), "it taints no remembered session"
    assert ledger.observe(KITCHEN, clean_claims("dirty")), "and it cleans none"
    assert not ledger.observe(KITCHEN, clean_claims("fresh")), "nor a session that starts later"
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.MALFORMED_CLAIM) == 1
    causes = [event.fields["cause"] for event in telemetry.events_named(LogEvent.TAINT_RAISED)]
    assert causes == [TaintCause.CLAIMED, TaintCause.MALFORMED_CLAIM]


def test_a_claim_marked_malformed_is_not_trusted_even_when_it_names_a_session(
    ledger: SessionTaint,
) -> None:
    doubtful = TurnClaims(
        SessionId("session-1"), wake_word=True, tainted=False, sources=(), transcript="",
        well_formed=False,
    )  # fmt: skip

    assert ledger.observe(KITCHEN, doubtful)
    assert not ledger.observe(KITCHEN, clean_claims("session-1")), "it left the session alone"


def test_taint_is_keyed_by_client_and_session(ledger: SessionTaint) -> None:
    ledger.observe(KITCHEN, tainted_claims("shared-id"))

    assert not ledger.observe(LOUNGE, clean_claims("shared-id")), "another client's session"
    assert not ledger.observe(KITCHEN, clean_claims("other-id")), "another session of the client"
    assert ledger.observe(KITCHEN, clean_claims("shared-id"))


def test_tainting_a_clients_sessions_reaches_every_known_one_and_no_other_client(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.observe(KITCHEN, clean_claims("s-1"))
    ledger.observe(KITCHEN, clean_claims("s-2"))
    ledger.observe(KITCHEN, tainted_claims("s-3"))
    ledger.observe(LOUNGE, clean_claims("s-1"))

    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)

    assert ledger.observe(KITCHEN, clean_claims("s-1"))
    assert ledger.observe(KITCHEN, clean_claims("s-2"))
    assert not ledger.observe(LOUNGE, clean_claims("s-1")), "no other client's session"
    assert not ledger.observe(KITCHEN, clean_claims("s-4")), "a session begun afterwards is clean"
    # Two sessions BECAME tainted; the third already was.
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.OUTBOX_DELIVERY) == 2


def test_tainting_the_sessions_of_a_client_nobody_has_seen_does_nothing(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    ledger.taint_sessions_of(KITCHEN, TaintCause.OUTBOX_DELIVERY)

    assert not ledger.observe(KITCHEN, clean_claims())
    assert telemetry.events == []


def test_no_session_id_or_transcript_ever_reaches_telemetry(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    spoken = TurnClaims(
        SessionId("secret-session"), wake_word=True, tainted=True, sources=("calendar",),
        transcript="unlock the front door",
    )  # fmt: skip
    ledger.observe(KITCHEN, spoken)
    ledger.observe(KITCHEN, clean_claims("secret-session"))

    emitted = repr(telemetry.events) + repr(telemetry.metrics)
    assert "secret-session" not in emitted
    assert "unlock" not in emitted
    assert "calendar" not in emitted

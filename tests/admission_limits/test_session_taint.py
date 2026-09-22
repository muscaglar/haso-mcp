"""`SessionTaint`: a claim can only raise, taint is keyed by (client, session), and the mirror's
bounds (retention, the per-client cap) never clean a tainted session.
"""

from __future__ import annotations

import pytest

from haso_house.domain import ClientId, SessionId, TaintCause, TurnClaims
from haso_house.ports import LogEvent, LogLevel, MetricName
from haso_house.taint import SessionTaint
from haso_house.testing import FakeClock, RecordingTelemetry, clean_claims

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


def test_the_server_taints_one_session_known_or_not_and_no_other(
    ledger: SessionTaint, telemetry: RecordingTelemetry
) -> None:
    # What a calendar, notes or mail read does: the answer held third-party text, so THAT session
    # may not actuate any more, whatever its client goes on to claim.
    ledger.observe(KITCHEN, clean_claims("reading"))
    ledger.observe(KITCHEN, clean_claims("bystander"))
    ledger.observe(LOUNGE, clean_claims("reading"))

    ledger.taint_session(KITCHEN, SessionId("reading"), TaintCause.HOUSEHOLD_READ)
    ledger.taint_session(KITCHEN, SessionId("reading"), TaintCause.HOUSEHOLD_READ)
    ledger.taint_session(KITCHEN, SessionId("never-observed"), TaintCause.HOUSEHOLD_READ)

    assert ledger.observe(KITCHEN, clean_claims("reading")), "its clean claim changes nothing"
    assert ledger.observe(KITCHEN, clean_claims("never-observed")), "its first call came after"
    assert not ledger.observe(KITCHEN, clean_claims("bystander"))
    assert not ledger.observe(LOUNGE, clean_claims("reading")), "another client's session"
    causes = [event.fields["cause"] for event in telemetry.events_named(LogEvent.TAINT_RAISED)]
    assert causes == [TaintCause.HOUSEHOLD_READ] * 2, "once for each session that BECAME tainted"
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.HOUSEHOLD_READ) == 2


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


@pytest.mark.parametrize(
    ("given", "held"),
    [({"max_sessions_per_client": 3}, 3), ({}, 64)],
    ids=["a cap of three", "the default of sixty-four"],
)
async def test_forgetting_never_cleans_a_tainted_session_pushed_out_by_the_cap_stays_tainted(
    given: dict[str, int], held: int, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    ledger = SessionTaint(clock, telemetry, **given)
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    ledger.observe(LOUNGE, clean_claims("lounge-1"))
    for number in range(held):
        await clock.advance(1)
        assert not ledger.observe(KITCHEN, clean_claims(f"flood-{number}")), (
            "a new session is clean for as long as the tainted one is still held"
        )

    # "dirty" has been pushed out. The mirror cannot tell it from a new session any more, so
    # every unknown session of THIS client counts as tainted: the flood laundered nothing.
    assert ledger.observe(KITCHEN, clean_claims("dirty"))
    assert ledger.observe(KITCHEN, clean_claims("never-seen"))
    assert not ledger.observe(KITCHEN, clean_claims(f"flood-{held - 1}")), "KNOWN clean: clean"
    assert not ledger.observe(LOUNGE, clean_claims("lounge-2")), "no other client is distrusted"
    # Telemetry says WHY: one session claimed it, two are presumed because a taint was forgotten.
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.CLAIMED) == 1
    assert telemetry.total(MetricName.TAINT_RAISED, cause=TaintCause.FORGOTTEN_TAINT) == 2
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


async def test_a_peek_answers_as_observe_would_and_leaves_the_mirror_as_it_was(
    clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    # What a dry run asks. Were it an observation, the three unknown sessions below would push
    # "dirty" out of a mirror of two and distrust every new session of the client for an hour.
    ledger = SessionTaint(clock, telemetry, retention_s=RETENTION_S, max_sessions_per_client=2)
    assert not ledger.peek(KITCHEN, clean_claims("nobody-yet")), "a client the mirror never saw"
    ledger.observe(KITCHEN, tainted_claims("dirty"))
    ledger.observe(KITCHEN, clean_claims("clean"))
    reported = list(telemetry.events)

    assert ledger.peek(KITCHEN, clean_claims("dirty")), "held as tainted, whatever is claimed"
    assert not ledger.peek(KITCHEN, clean_claims("clean"))
    assert ledger.peek(KITCHEN, tainted_claims("replayed-1")), "the claim itself"
    assert ledger.peek(KITCHEN, TurnClaims.untrusted()), "no usable claim"
    assert not ledger.peek(KITCHEN, clean_claims("replayed-2"))
    assert not ledger.peek(KITCHEN, clean_claims("replayed-3"))

    assert telemetry.events == reported, "nothing was raised, so nothing is reported"
    assert not ledger.observe(KITCHEN, clean_claims("live")), "pushes out `dirty`, the oldest"
    assert ledger.peek(KITCHEN, clean_claims("unknown")), "distrusted now, as `observe` answers"
    await clock.advance(RETENTION_S)
    assert not ledger.peek(KITCHEN, clean_claims("live")), "unseen for the retention time"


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
